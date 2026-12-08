/**
 * 分组归属的前端口径。
 *
 * 侧栏给管理员看的是「所有人的分组并列」，每个节点都带 owner_id / owner_display；
 * 但**选**分组时只能选自己的：后端在新建、改归属、批量归组时都会拦
 * 「该分组属于其他成员」，把别人的分组列出来，等于让人选完再被打回。
 *
 * 这几条规则以前散在四个组件里各写一遍，还都漏了归属过滤（同一个名字出现四次），
 * 所以收成一处，谁要下拉就调这里。
 */

/** 只留下某个成员名下的分组。拿不到 ownerId 时返回空——宁可列表空着，也别把别人的露出来 */
export function rootsOf(items, ownerId) {
  if (ownerId === null || ownerId === undefined || ownerId === '') return []
  const want = String(ownerId)
  return (items || []).filter((n) => String(n.owner_id) === want)
}

/**
 * 树 → 下拉项。一级在前，子级缩进紧跟父级。
 * 不带「未归类」，它是所有下拉都有的固定项，由组件自己补在最上面。
 */
export function toOptions(roots) {
  const out = []
  for (const node of roots || []) {
    out.push({ id: String(node.id), label: node.name, depth: 0, count: node.count || 0 })
    for (const kid of node.children || []) {
      out.push({ id: String(kid.id), label: kid.name, depth: 1, count: kid.count || 0 })
    }
  }
  return out
}

/** 一步到位：某个成员可选的分组项 */
export function optionsFor(items, ownerId) {
  return toOptions(rootsOf(items, ownerId))
}
