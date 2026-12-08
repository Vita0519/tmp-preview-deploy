<script setup>
/**
 * 分组选择器：替代原生 <select>。
 *
 * 为什么不用 <select>：原生下拉的宽度按最长选项算（长名字会把整行撑开），
 * 弹出的列表是系统样式，也放不进层级关系。这里自己做，宽度固定、两级分组能缩进，
 * 选项多了才有搜索框。
 *
 * 归属规则不在这里判：调用方用 collections.js 的 optionsFor() 先筛好再传进来。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import Icon from './Icon.vue'

const props = defineProps({
  modelValue: { type: [String, Number], default: '' },
  /** [{ id, label, depth, count }]，不含「未归类」——组件自己补在最上面 */
  options: { type: Array, default: () => [] },
  /** 空值那一行叫什么。新建项目是「未归类」，导入书签是「顶层」 */
  noneLabel: { type: String, default: '未归类' },
  placeholder: { type: String, default: '' },
  /** 面板底部的说明，讲清「为什么只列这些」 */
  hint: { type: String, default: '' },
  disabled: Boolean,
})

const emit = defineEmits(['update:modelValue'])

const open = ref(false)
const query = ref('')
const active = ref(-1)
const wrap = ref(null)
const panel = ref(null)
const searchEl = ref(null)
const pos = ref({ left: 0, top: 0, width: 0, up: false })

const val = computed(() => String(props.modelValue ?? ''))
const current = computed(() => props.options.find((o) => String(o.id) === val.value) || null)
const label = computed(() => current.value?.label || props.placeholder || props.noneLabel)

const rows = computed(() => {
  const all = [{ id: '', label: props.noneLabel, depth: 0, count: 0 }, ...props.options]
  const q = query.value.trim().toLowerCase()
  return q ? all.filter((o) => o.label.toLowerCase().includes(q)) : all
})
// 选项少的时候搜索框只是噪音，够长才给
const showSearch = computed(() => props.options.length >= 8)

function place() {
  const r = wrap.value?.getBoundingClientRect()
  if (!r) return
  // 下拉和触发器同宽：它是这个字段的一部分，宽度缩一截会像飘在旁边的小窗，
  // 和上下那些整行输入框也对不齐。窄屏下再夹到视口里（抽屉里那个 190 宽的就跟着 190）。
  const width = Math.max(180, Math.min(Math.round(r.width), window.innerWidth - 16))
  const h = panel.value?.offsetHeight || 0
  const below = window.innerHeight - r.bottom - 12
  const up = h > below && r.top > below
  const next = {
    left: Math.max(8, Math.min(Math.round(r.left), window.innerWidth - width - 8)),
    top: Math.round(up ? r.top - h - 6 : r.bottom + 6),
    width,
    up,
  }
  const p = pos.value
  if (p.left === next.left && p.top === next.top && p.width === next.width && p.up === next.up) return
  pos.value = next
}

// 面板高度不是一次就定的：行渲染、说明换行、字体替换都会让它的实际高度变，
// 位置是按高度往上翻的，差几十像素就会和触发器之间空出一道缝。盯住它，变了就重算。
let ro = null
function trackSize() {
  ro?.disconnect()
  if (!panel.value || typeof ResizeObserver === 'undefined') return
  ro = new ResizeObserver(() => place())
  ro.observe(panel.value)
}

async function openMenu(step = 0) {
  if (props.disabled || open.value) return
  open.value = true
  query.value = ''
  await nextTick()
  const idx = rows.value.findIndex((o) => String(o.id) === val.value)
  active.value = idx >= 0 ? idx : 0
  if (step) move(step)
  place()
  trackSize()
  requestAnimationFrame(place) // 首帧还会再排一次，补一次更稳
  if (showSearch.value) searchEl.value?.focus()
}

function close(refocus = false) {
  if (!open.value) return
  open.value = false
  query.value = ''
  active.value = -1
  ro?.disconnect()
  ro = null
  if (refocus) wrap.value?.querySelector('button')?.focus()
}

function pick(o) {
  emit('update:modelValue', o.id)
  close(true)
}

function move(step) {
  const n = rows.value.length
  if (!n) return
  const cur = active.value < 0 ? (step > 0 ? -1 : 0) : active.value
  active.value = (cur + step + n) % n
}

function onTriggerKey(e) {
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (open.value) move(e.key === 'ArrowDown' ? 1 : -1)
    else openMenu(e.key === 'ArrowDown' ? 1 : 0)
  } else if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault()
    open.value ? pick(rows.value[active.value] || rows.value[0]) : openMenu()
  } else if (e.key === 'Escape' && open.value) {
    e.preventDefault()
    e.stopPropagation()
    close(true)
  }
}

function onListKey(e) {
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    move(e.key === 'ArrowDown' ? 1 : -1)
  } else if (e.key === 'Enter') {
    e.preventDefault()
    if (rows.value.length) pick(rows.value[active.value] || rows.value[0])
  } else if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    close(true)
  } else if (e.key === 'Tab') {
    close()
  }
}

function onDocDown(e) {
  if (!open.value) return
  if (wrap.value?.contains(e.target) || panel.value?.contains(e.target)) return
  close()
}
const onRelayout = () => (open.value ? place() : null)

watch(open, (v) => {
  const m = v ? 'addEventListener' : 'removeEventListener'
  document[m]('pointerdown', onDocDown, true)
  window[m]('resize', onRelayout)
  window[m]('scroll', onRelayout, true)
})
watch(rows, () => {
  if (active.value >= rows.value.length) active.value = Math.max(0, rows.value.length - 1)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocDown, true)
  window.removeEventListener('resize', onRelayout)
  window.removeEventListener('scroll', onRelayout, true)
  ro?.disconnect()
})
</script>

<template>
  <div ref="wrap" class="cpick">
    <button
      type="button"
      class="field cpbtn"
      :class="{ open, unset: !current }"
      :disabled="disabled"
      aria-haspopup="listbox"
      :aria-expanded="open"
      @click="open ? close(true) : openMenu()"
      @keydown="onTriggerKey"
    >
      <Icon name="folder" :size="14" class="cpico" />
      <span class="cplabel">{{ label }}</span>
      <Icon name="chevron" :size="14" class="cpcaret" />
    </button>

    <!-- Teleport 放在根节点里面：根节点保持唯一，调用方传的 class 才能落到 .cpick 上 -->
    <Teleport to="body">
    <div
      v-if="open"
      ref="panel"
      class="cpdrop"
      role="listbox"
      :style="{
        left: pos.left + 'px',
        top: pos.top + 'px',
        width: pos.width + 'px',
      }"
      @keydown="onListKey"
    >
      <div v-if="showSearch" class="cpsearch">
        <Icon name="search" :size="13" />
        <input ref="searchEl" v-model="query" placeholder="搜索分组" spellcheck="false" />
      </div>

      <div class="cplist">
        <button
          v-for="(o, i) in rows"
          :key="o.id || 'none'"
          type="button"
          class="cprow"
          :class="{ on: String(o.id) === val, active: i === active, sub: o.depth > 0 }"
          @mouseenter="active = i"
          @click="pick(o)"
        >
          <span class="cpname">{{ o.label }}</span>
          <span v-if="o.count" class="cpnum num">{{ o.count }}</span>
          <Icon v-if="String(o.id) === val" name="check" :size="14" class="cpcheck" />
        </button>
        <div v-if="!rows.length" class="cpnone">没有匹配的分组</div>
      </div>

      <div v-if="hint" class="cphint">{{ hint }}</div>
    </div>
    </Teleport>
  </div>
</template>

<style scoped>
.cpick { position: relative; }

.cpbtn {
  display: flex; align-items: center; gap: 8px;
  width: 100%; min-width: 0; text-align: left; cursor: pointer;
}
.cpbtn:disabled { cursor: not-allowed; opacity: 0.6; }
.cpbtn.open { border-color: var(--brand); box-shadow: 0 0 0 3px rgba(var(--brand-rgb), 0.18); background: var(--surface); }
.cpico { flex: 0 0 auto; color: var(--ink-4); }
.cplabel { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cpbtn.unset .cplabel { color: var(--ink-3); }
.cpcaret { flex: 0 0 auto; color: var(--ink-4); transition: transform 0.16s var(--ease); }
.cpbtn.open .cpcaret { transform: rotate(180deg); }

/* 下拉层挂在 body 上：弹窗内容可滚动，放在里面会被裁掉 */
.cpdrop {
  position: fixed;
  z-index: calc(var(--z-modal) + 1);
  display: flex; flex-direction: column;
  max-height: 296px;
  padding: 4px;
  background: var(--surface);
  border: 1px solid var(--line-2);
  border-radius: var(--radius-sm);
  box-shadow: var(--shadow-pop);
}

.cpsearch {
  display: flex; align-items: center; gap: 6px;
  height: 32px; padding: 0 8px; margin-bottom: 4px;
  border: 1px solid var(--line); border-radius: var(--radius-xs);
  background: var(--surface-2); color: var(--ink-4);
}
.cpsearch input {
  flex: 1 1 auto; min-width: 0; height: 100%;
  border: 0; background: transparent; outline: none; font-size: 12.5px;
}

.cplist { overflow-y: auto; min-height: 0; }
.cprow {
  display: flex; align-items: center; gap: 8px;
  width: 100%; height: 32px; padding: 0 8px;
  border: 0; border-radius: var(--radius-xs); background: transparent;
  font-size: 12.5px; color: var(--ink-2); text-align: left; cursor: pointer;
  transition: background-color 0.12s var(--ease), color 0.12s var(--ease);
}
/* 二级分组缩进一格，用左边一条线表示层级，比再加符号干净 */
.cprow.sub { padding-left: 28px; position: relative; }
.cprow.sub::before {
  content: ''; position: absolute; left: 16px; top: 8px; bottom: 8px;
  width: 1px; background: var(--line-2);
}
.cprow.active { background: rgba(var(--ink-rgb), 0.06); color: var(--ink); }
.cprow.on { color: var(--ink); font-weight: 500; }
.cpname { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cpnum { flex: 0 0 auto; font-size: 11px; color: var(--ink-4); }
.cpcheck { flex: 0 0 auto; color: var(--brand); }

.cpnone { padding: 10px 8px; font-size: 12px; color: var(--ink-4); }
.cphint {
  margin-top: 4px; padding: 8px 8px 4px;
  border-top: 1px solid var(--line);
  font-size: 11px; line-height: 1.5; color: var(--ink-4);
}
</style>
