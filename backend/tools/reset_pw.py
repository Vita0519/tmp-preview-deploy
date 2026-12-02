#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容器内重置账号密码：唯一管理员把自己锁在外面时的最后一条路。

只在本机（容器内）跑，因为它直接改 SQLite。故意不做成 HTTP 接口——
任何网络可达的重置入口都是后门，无论加多少校验。

    docker exec -it tmp-preview python /app/backend/tools/reset_pw.py
    docker exec -it tmp-preview python /app/backend/tools/reset_pw.py admin
    docker exec -it tmp-preview python /app/backend/tools/reset_pw.py admin -p '临时密码'

不带账号时列出所有人让你挑。重置完成后该账号的全部会话会被清空，
也就是「改密码」在别的设备上真的生效了，而不是只换了个哈希。
"""
import argparse
import secrets
import sqlite3
import sys
import time
from pathlib import Path

# 往上找到含 app/security.py 的那层（正常就是 backend/），放进 sys.path。
# 这样 `python /app/backend/tools/reset_pw.py` 能 import app.*。
# 找不到时再试几个常见位置——**临时 `docker cp` 到 /tmp 也能直接跑**，
# 不用先 mkdir /app/backend/tools 把目录结构补齐。
def _backend_root() -> Path:
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "app" / "security.py").exists():
            return p
    for guess in (Path("/app/backend"), Path.cwd() / "backend", here.parents[1]):
        if (guess / "app" / "security.py").exists():
            return guess
    return here.parents[1]


sys.path.insert(0, str(_backend_root()))

from app.config import DB_PATH  # noqa: E402
from app.security import hash_password  # noqa: E402

# 去掉 l/I/O/0/1 —— 这串密码要被人看着屏幕抄下来，别在形近字符上折腾他
ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MIN_LEN = 6


def gen_password(n: int = 14) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(n))


def now_ms() -> int:
    return int(time.time() * 1000)


def connect() -> sqlite3.Connection:
    if not DB_PATH.exists():
        sys.exit(
            f"找不到数据库：{DB_PATH}\n"
            f"如果是在宿主机上跑，先确认 DATA_DIR 指向数据目录；容器里就是 /data/db.sqlite3。"
        )
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT u.id, u.username, u.display_name, u.role, u.active, "
        "  (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.expires_at>?) AS sess "
        "FROM users u ORDER BY u.id",
        (now_ms(),),
    ).fetchall()


def _w(s: str) -> int:
    """终端显示宽度：中文/全角占 2 格，f-string 的 :<16 按字符数算会错位。"""
    return sum(2 if ord(c) > 0x2E80 else 1 for c in s)


def _pad(s: str, width: int) -> str:
    return s + " " * max(0, width - _w(s))


def print_users(rows: list[sqlite3.Row]) -> None:
    if not rows:
        sys.exit("库里一个账号都没有。清空 /data/db.sqlite3 后重启容器会自动重建管理员。")
    print("\n   #   账号              角色      状态    会话")
    print("  " + "-" * 50)
    for i, r in enumerate(rows, 1):
        role = {"admin": "管理员", "publisher": "可发布", "viewer": "仅浏览"}.get(r["role"], r["role"])
        state = "启用" if r["active"] else "停用"
        name = r["username"]
        dn = (r["display_name"] or "").strip()
        if dn and dn != r["username"]:
            name = f"{r['username']}（{dn}）"
        print(f"  {i:>2}   {_pad(name, 18)}{_pad(role, 10)}{_pad(state, 8)}{r['sess']:>4}")
    print()


def pick(rows: list[sqlite3.Row]) -> sqlite3.Row:
    print_users(rows)
    try:
        raw = input("要重置哪个账号？输入序号或用户名：").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        sys.exit(1)
    if not raw:
        print("没有输入，已取消。")
        sys.exit(1)
    if raw.isdigit():
        idx = int(raw)
        if not 1 <= idx <= len(rows):
            sys.exit(f"序号超出范围：{raw}")
        return rows[idx - 1]
    for r in rows:
        if r["username"].lower() == raw.lower():
            return r
    sys.exit(f"没有这个账号：{raw}")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="重置账号密码并清空其会话（容器内使用）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python /app/backend/tools/reset_pw.py            # 列出账号，交互选一个\n"
            "  python /app/backend/tools/reset_pw.py admin      # 直接重置 admin\n"
            "  python /app/backend/tools/reset_pw.py admin -y   # 不问，直接改\n"
        ),
    )
    ap.add_argument("username", nargs="?", help="要重置的账号；省略则列出所有账号让你选")
    ap.add_argument("-p", "--password", help="指定新密码（不填就随机生成 14 位）")
    ap.add_argument("-l", "--list", action="store_true", help="只列账号，不改任何东西")
    ap.add_argument("-y", "--yes", action="store_true", help="跳过确认")
    args = ap.parse_args()

    conn = connect()
    rows = list_users(conn)

    if args.list:
        print_users(rows)
        return

    if args.username:
        row = next((r for r in rows if r["username"].lower() == args.username.lower()), None)
        if not row:
            print_users(rows)
            sys.exit(f"\n没有这个账号：{args.username}")
    else:
        row = pick(rows)

    pw = args.password or gen_password()
    if len(pw) < MIN_LEN:
        sys.exit(f"密码至少 {MIN_LEN} 位。")

    role = {"admin": "管理员", "publisher": "可发布", "viewer": "仅浏览"}.get(row["role"], row["role"])
    warn = ""
    if row["role"] == "admin" and row["active"]:
        others = conn.execute(
            "SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id<>?", (row["id"],)
        ).fetchone()["c"]
        if not others:
            warn = "这是最后一个启用的管理员，重置完请务必把新密码记下来。"

    print(f"\n账号：{row['username']}    角色：{role}")
    if not row["active"]:
        print("注意：这个账号当前是停用状态，重置密码不会让它恢复启用。")
    if warn:
        print(f"注意：{warn}")
    print(f"将清空该账号 {row['sess']} 个在线会话，其他设备上的登录会立即失效。")

    if not args.yes:
        try:
            if input("确认重置？[y/N] ").strip().lower() not in ("y", "yes"):
                print("已取消。")
                return
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            sys.exit(1)

    with conn:
        conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (hash_password(pw), row["id"]),
        )
        killed = conn.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],)).rowcount

    print("\n" + "=" * 46)
    print(f"  账号：{row['username']}")
    print(f"  新密码：{pw}")
    print(f"  已清空会话：{killed} 个")
    print("=" * 46)
    print("\n现在去登录，进去第一件事是到「设置 → 修改密码」换成自己记得住的。")
    print("这条随机密码只在上面出现过一次，不会写进任何日志。")


if __name__ == "__main__":
    main()
