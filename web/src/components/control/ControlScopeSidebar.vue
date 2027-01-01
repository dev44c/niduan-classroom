<template>
  <aside class="scope-sidebar">
    <div class="scope-search-wrap">
      <el-input
        v-model="keyword"
        size="small"
        clearable
        placeholder="搜索分组或设备名称/IP"
      >
        <template #prefix>
          <span class="search-glyph">⌕</span>
        </template>
      </el-input>
    </div>

    <div class="scope-scroll">
      <!-- 全部设备（默认） -->
      <div v-if="showGlobal" class="scope-section">
        <div
          class="scope-item scope-item-global"
          :class="{ active: selectedLayer === 'global' }"
          @click="emitSelect('global', '', '全部设备（默认）')"
        >
          <div class="scope-item-main">
            <span class="scope-title">全部设备（默认）</span>
            <span class="scope-meta">默认规则，适用于所有未单独设置的设备</span>
          </div>
          <span
            v-if="globalBadge"
            class="scope-pill"
            :class="`is-${globalBadge.tone}`"
          >
            {{ globalBadge.text }}
          </span>
        </div>
      </div>

      <!-- 按分组设置 -->
      <div class="scope-section">
        <button type="button" class="scope-section-head" @click="groupsOpen = !groupsOpen">
          <span>按分组设置</span>
          <span class="scope-section-meta">
            {{ filteredGroups.length }}
            <span class="caret" :class="{ collapsed: !groupsOpen }">▾</span>
          </span>
        </button>

        <div v-show="groupsOpen" class="scope-list">
          <div
            v-for="g in filteredGroups"
            :key="g.id"
            class="scope-item"
            :class="{ active: selectedLayer === 'group' && selectedTargetId === String(g.id) }"
            @click="emitSelect('group', String(g.id), g.name)"
          >
            <div class="scope-item-main">
              <span class="scope-title" :title="g.name">{{ g.name }}</span>
              <span class="scope-meta">{{ groupMeta(g.id) }}</span>
            </div>
            <div class="scope-item-badges">
              <span
                v-if="getRuleCount('group', String(g.id)) > 0"
                class="scope-count"
                :title="`本分组单独配置了 ${getRuleCount('group', String(g.id))} 条规则`"
              >
                +{{ getRuleCount('group', String(g.id)) }}
              </span>
              <span
                v-if="getBadge('group', String(g.id))"
                class="scope-pill"
                :class="`is-${getBadge('group', String(g.id))!.tone}`"
              >
                {{ getBadge('group', String(g.id))!.text }}
              </span>
            </div>
          </div>
          <div v-if="filteredGroups.length === 0" class="scope-empty">
            {{ keyword ? '无匹配分组' : '暂无设备分组' }}
          </div>
        </div>
      </div>

      <!-- 按单台设备设置 -->
      <div class="scope-section">
        <button type="button" class="scope-section-head" @click="devicesOpen = !devicesOpen">
          <span>按单台设备设置</span>
          <span class="scope-section-meta">
            {{ onlineRegularCount }}/{{ filteredRegularDevices.length }}
            <span class="caret" :class="{ collapsed: !devicesOpen }">▾</span>
          </span>
        </button>

        <div v-show="devicesOpen" class="scope-list">
          <div
            v-for="d in filteredRegularDevices"
            :key="d.id"
            class="scope-item"
            :class="{ active: selectedLayer === 'device' && selectedTargetId === d.id }"
            @click="emitSelect('device', d.id, deviceLabel(d))"
          >
            <div class="scope-item-main">
              <div class="scope-title-row">
                <span class="status-dot" :class="{ online: d.status === 'online' }" />
                <span class="scope-title" :title="deviceLabel(d)">{{ deviceLabel(d) }}</span>
              </div>
              <span class="scope-meta">{{ deviceMeta(d) }}</span>
            </div>
            <div class="scope-item-badges">
              <span
                v-if="getRuleCount('device', d.id) > 0"
                class="scope-count"
                :title="`本设备单独配置了 ${getRuleCount('device', d.id)} 条规则`"
              >
                +{{ getRuleCount('device', d.id) }}
              </span>
              <span
                v-if="getBadge('device', d.id)"
                class="scope-pill"
                :class="`is-${getBadge('device', d.id)!.tone}`"
              >
                {{ getBadge('device', d.id)!.text }}
              </span>
            </div>
          </div>
          <div v-if="filteredRegularDevices.length === 0" class="scope-empty">
            {{ keyword ? '无匹配设备' : '暂无学生机设备' }}
          </div>
        </div>
      </div>

      <!-- 大屏设备（只读说明，不参与全局/分组管控） -->
      <div v-if="filteredBigscreenDevices.length > 0" class="scope-section">
        <button type="button" class="scope-section-head" @click="bigscreensOpen = !bigscreensOpen">
          <span>大屏设备（不参与通用管控）</span>
          <span class="scope-section-meta">
            {{ filteredBigscreenDevices.length }}
            <span class="caret" :class="{ collapsed: !bigscreensOpen }">▾</span>
          </span>
        </button>
        <div v-show="bigscreensOpen" class="scope-list">
          <div
            v-for="d in filteredBigscreenDevices"
            :key="d.id"
            class="scope-item is-bigscreen"
            :class="{ active: allowBigscreenSelect && selectedLayer === 'device' && selectedTargetId === d.id }"
            @click="allowBigscreenSelect && emitSelect('device', d.id, deviceLabel(d))"
          >
            <div class="scope-item-main">
              <div class="scope-title-row">
                <span class="status-dot" :class="{ online: d.status === 'online' }" />
                <span class="scope-title">{{ deviceLabel(d) }}</span>
              </div>
              <span class="scope-meta">教室大屏 · 自动豁免全局与分组管控</span>
            </div>
            <span class="scope-pill is-muted">大屏</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 底部单独设置汇总入口 -->
    <div v-if="overrideCount > 0" class="scope-footer">
      <div class="scope-footer-text">
        <span class="override-dot" />
        <span><strong>{{ overrideCount }}</strong> 项已单独设置开关</span>
      </div>
      <button type="button" class="scope-footer-btn" @click="emit('manage-overrides')">
        管理 / 恢复继承
      </button>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

export type ControlLayer = 'global' | 'group' | 'device'

export interface ScopeBadge {
  text: string
  tone: 'ok' | 'bad' | 'warn' | 'brand' | 'muted'
}

export interface ScopeGroupItem {
  id: number
  name: string
}

export interface ScopeDeviceItem {
  id: string
  device_name?: string
  name?: string
  ip_address?: string
  status?: string
  group_id?: number | null
  group_name?: string
  is_bigscreen?: boolean | number
}

const props = withDefaults(defineProps<{
  selectedLayer: ControlLayer
  selectedTargetId: string
  groups: ScopeGroupItem[]
  devices: ScopeDeviceItem[]
  showGlobal?: boolean
  globalBadge?: ScopeBadge | null
  /** key format: `group:${id}` or `device:${id}` */
  badges?: Record<string, ScopeBadge | undefined>
  /** optional rule count per scope key */
  ruleCounts?: Record<string, number | undefined>
  overrideCount?: number
  allowBigscreenSelect?: boolean
}>(), {
  showGlobal: true,
  globalBadge: null,
  badges: () => ({}),
  ruleCounts: () => ({}),
  overrideCount: 0,
  allowBigscreenSelect: false,
})

const emit = defineEmits<{
  (e: 'select', payload: { layer: ControlLayer; targetId: string; label: string }): void
  (e: 'manage-overrides'): void
}>()

const keyword = ref('')
const groupsOpen = ref(true)
const devicesOpen = ref(true)
const bigscreensOpen = ref(false)

function isBigscreen(d: ScopeDeviceItem): boolean {
  return Boolean(d.is_bigscreen)
}

function deviceLabel(d: ScopeDeviceItem): string {
  return d.device_name || d.name || d.id
}

const groupStats = computed(() => {
  const map = new Map<number, { total: number; online: number }>()
  for (const d of props.devices) {
    if (isBigscreen(d) || d.group_id == null) continue
    const st = map.get(d.group_id) || { total: 0, online: 0 }
    st.total += 1
    if (d.status === 'online') st.online += 1
    map.set(d.group_id, st)
  }
  return map
})

const groupNameMap = computed(() => {
  const map = new Map<number, string>()
  for (const g of props.groups) map.set(g.id, g.name)
  return map
})

function groupMeta(gid: number): string {
  const st = groupStats.value.get(gid)
  if (!st || st.total === 0) return '0 台设备'
  return `${st.online}/${st.total} 台在线`
}

function deviceMeta(d: ScopeDeviceItem): string {
  const parts: string[] = []
  const gname = d.group_name || (d.group_id != null ? groupNameMap.value.get(d.group_id) : '')
  if (gname) parts.push(gname)
  if (d.ip_address) parts.push(d.ip_address)
  return parts.join(' · ') || (d.status === 'online' ? '在线' : '离线')
}

const normalizedKw = computed(() => keyword.value.trim().toLowerCase())

const filteredGroups = computed(() => {
  const kw = normalizedKw.value
  if (!kw) return props.groups
  return props.groups.filter((g) => g.name.toLowerCase().includes(kw))
})

const regularDevices = computed(() => props.devices.filter((d) => !isBigscreen(d)))
const bigscreenDevices = computed(() => props.devices.filter((d) => isBigscreen(d)))

function matchDevice(d: ScopeDeviceItem, kw: string): boolean {
  const gname = d.group_name || (d.group_id != null ? groupNameMap.value.get(d.group_id) || '' : '')
  return (
    deviceLabel(d).toLowerCase().includes(kw) ||
    d.id.toLowerCase().includes(kw) ||
    (d.ip_address || '').toLowerCase().includes(kw) ||
    gname.toLowerCase().includes(kw)
  )
}

const filteredRegularDevices = computed(() => {
  const kw = normalizedKw.value
  const list = kw ? regularDevices.value.filter((d) => matchDevice(d, kw)) : regularDevices.value
  // 在线排前面，同状态按名称排序
  return [...list].sort((a, b) => {
    const ao = a.status === 'online' ? 0 : 1
    const bo = b.status === 'online' ? 0 : 1
    if (ao !== bo) return ao - bo
    return deviceLabel(a).localeCompare(deviceLabel(b), 'zh-CN')
  })
})

const filteredBigscreenDevices = computed(() => {
  const kw = normalizedKw.value
  return kw ? bigscreenDevices.value.filter((d) => matchDevice(d, kw)) : bigscreenDevices.value
})

const onlineRegularCount = computed(
  () => filteredRegularDevices.value.filter((d) => d.status === 'online').length,
)

function getBadge(layer: 'group' | 'device', id: string): ScopeBadge | undefined {
  return props.badges[`${layer}:${id}`]
}

function getRuleCount(layer: 'group' | 'device', id: string): number {
  return Number(props.ruleCounts[`${layer}:${id}`] || 0)
}

function emitSelect(layer: ControlLayer, targetId: string, label: string) {
  emit('select', { layer, targetId, label })
}
</script>

<style scoped lang="scss">
.scope-sidebar {
  width: 264px;
  flex-shrink: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: var(--e1);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  max-height: calc(100vh - 178px);
}

.scope-search-wrap {
  padding: 12px 12px 10px;
  border-bottom: 1px solid var(--line-soft);

  .search-glyph {
    font-size: 13px;
    color: var(--ink-400);
  }
}

.scope-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
}

.scope-section + .scope-section {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--line-soft);
}

.scope-section-head {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 8px 6px;
  background: transparent;
  border: none;
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-500);

  &:hover {
    color: var(--ink-800, var(--ink-900));
  }
}

.scope-section-meta {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: var(--ink-400);
}

.caret {
  display: inline-block;
  transition: transform 0.16s var(--ease);
  &.collapsed {
    transform: rotate(-90deg);
  }
}

.scope-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.scope-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 9px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background-color 0.14s var(--ease), border-color 0.14s var(--ease);

  &:hover {
    background: var(--surface-2);
  }

  &.active {
    background: var(--brand-soft);
    border-color: color-mix(in srgb, var(--brand) 30%, transparent);

    .scope-title {
      color: var(--brand-ink, var(--brand));
      font-weight: 600;
    }
  }

  &.is-bigscreen {
    opacity: 0.72;
    cursor: default;
  }
}

.scope-item-global {
  background: var(--surface-2);
  border-color: var(--line-soft);
}

.scope-item-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.scope-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--ink-300);

  &.online {
    background: var(--good);
  }
}

.scope-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-900);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.scope-meta {
  font-size: 11px;
  color: var(--ink-400);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.scope-item-badges {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.scope-count {
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--brand);
  background: var(--brand-soft);
  padding: 1px 6px;
  border-radius: 999px;
}

.scope-pill {
  font-size: 11px;
  font-weight: 600;
  line-height: 1.4;
  padding: 2px 7px;
  border-radius: 999px;
  white-space: nowrap;

  &.is-ok {
    color: var(--good);
    background: var(--good-soft);
  }
  &.is-bad {
    color: var(--bad);
    background: var(--bad-soft);
  }
  &.is-warn {
    color: var(--warn);
    background: var(--warn-soft);
  }
  &.is-brand {
    color: var(--brand);
    background: var(--brand-soft);
  }
  &.is-muted {
    color: var(--ink-500);
    background: var(--surface-2);
    border: 1px solid var(--line);
  }
}

.scope-empty {
  padding: 10px 8px;
  font-size: 12px;
  color: var(--ink-400);
  text-align: center;
}

.scope-footer {
  border-top: 1px solid var(--line);
  background: var(--warn-soft);
  padding: 10px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.scope-footer-text {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-700);
}

.override-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warn);
  flex-shrink: 0;
}

.scope-footer-btn {
  border: 1px solid color-mix(in srgb, var(--warn) 42%, transparent);
  background: var(--surface);
  color: var(--ink-900);
  font-size: 12px;
  font-weight: 600;
  padding: 4px 9px;
  border-radius: 7px;
  cursor: pointer;
  white-space: nowrap;

  &:hover {
    border-color: var(--warn);
    color: var(--warn);
  }
}

@media (max-width: 960px) {
  .scope-sidebar {
    width: 100%;
    max-height: 260px;
  }
}
</style>
