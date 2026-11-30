/*!
 * pv-share.js —— 页面侧的分享数据短 ID（配合 tmp-preview 的 /api/share）
 *
 * 干什么：把「整份页面状态」存到预览站，换回一个 8 位 ID；
 *         分享链接变成 https://站点/v/<slug>/#s=<id>，一百来字节。
 *
 * 前提：项目开了分享存储（agentctl set <slug> --share --share-ttl 30）。
 * 限制：单条 200KB、单 IP 每分钟 10 次、单项目 50MB。
 *
 * 用法：
 *   const { id } = await PVShare.save('flority-cn-v2', { flowers: [...], vase: '青瓷' })
 *   const link = PVShare.link('flority-cn-v2', id)     // 直接发出去
 *   const id2 = PVShare.readId()                        // 打开分享链接时读出来
 *   const state = await PVShare.load('flority-cn-v2', id2)
 *
 * 兜底：load 失败（过期/被清）返回 null，别让页面白屏 —— 回退到本地状态或空画布。
 */
(function (global) {
  'use strict'

  // 同源部署留空；页面和 API 不同域时写死站点地址
  var BASE = ''
  var MAX_BYTES = 200 * 1024

  function detailOf(payload, status) {
    if (payload && typeof payload.detail === 'string') return payload.detail
    if (status === 403) return '这个项目没开启分享存储'
    if (status === 413) return '内容太大（上限 200KB）'
    if (status === 429) return '存得太频繁，等一分钟再试'
    if (status === 507) return '这个项目的分享存储已满'
    if (status === 404) return '分享不存在或已过期'
    return 'HTTP ' + status
  }

  /** 存一段数据，返回 {id, expires_at}；超限会抛错（错误文案可直接 toast） */
  async function save(slug, data) {
    var text = typeof data === 'string' ? data : JSON.stringify(data)
    var size = new TextEncoder().encode(text).length
    if (size > MAX_BYTES) throw new Error('内容 ' + Math.round(size / 1024) + 'KB，超过 200KB 上限')
    var res = await fetch(BASE + '/api/share/' + encodeURIComponent(slug), {
      method: 'POST',
      headers: { 'Content-Type': 'text/plain;charset=utf-8' },
      body: text,
    })
    var body = null
    try {
      body = await res.json()
    } catch (e) {
      /* 非 JSON 就当空 */
    }
    if (!res.ok || !body || !body.id) throw new Error(detailOf(body, res.status))
    return body
  }

  /** 读回原始文本；不存在/过期返回 null（不抛错，方便页面兜底） */
  async function load(slug, id) {
    if (!id) return null
    try {
      var res = await fetch(BASE + '/api/share/' + encodeURIComponent(slug) + '/' + encodeURIComponent(id))
      if (!res.ok) return null
      return await res.text()
    } catch (e) {
      return null
    }
  }

  /** 读回并 JSON.parse；失败同样返回 null */
  async function loadJSON(slug, id) {
    var text = await load(slug, id)
    if (text == null) return null
    try {
      return JSON.parse(text)
    } catch (e) {
      return null
    }
  }

  /** 拼分享链接：/v/<slug>/#s=<id> */
  function link(slug, id) {
    var origin = global.location ? global.location.origin : ''
    return origin + '/v/' + slug + '/#s=' + id
  }

  /** 从当前地址里读 8 位 ID（支持 #s=xxx 和 ?s=xxx） */
  function readId() {
    if (!global.location) return ''
    var hash = global.location.hash || ''
    var m = hash.match(/[#&]s=([A-Za-z0-9]{8})(?:&|$)/)
    if (m) return m[1]
    try {
      return new URLSearchParams(global.location.search).get('s') || ''
    } catch (e) {
      return ''
    }
  }

  global.PVShare = {
    save: save,
    load: load,
    loadJSON: loadJSON,
    link: link,
    readId: readId,
    MAX_BYTES: MAX_BYTES,
  }
})(typeof window !== 'undefined' ? window : globalThis)
