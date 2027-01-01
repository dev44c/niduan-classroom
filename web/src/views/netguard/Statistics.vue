<template>
  <div class="ng-stats">
    <!-- 顶部扁平工具栏 -->
    <div class="stats-bar">
      <div class="stats-bar-left">
        <UiSegmented v-model="viewMode" size="sm" :options="viewOptions" />
        <span class="stats-sub">{{ headerSubtitle }}</span>
      </div>

      <div v-if="viewMode === 'wall'" class="stats-bar-right">
        <UiSegmented
          :model-value="String(sinceHours)"
          size="sm"
          :options="rangeOptions"
          @update:model-value="(v) => setRange(Number(v))"
        />

        <el-select
          v-model="deviceId"
          filterable
          clearable
          placeholder="全部设备"
          size="small"
          style="width: 180px"
          @change="reloadAll"
        >
          <DeviceOptions :devices="devices.devices">
            <template #default="{ device }">
              <el-option :value="device.id" :label="deviceDisplayName(device)" />
            </template>
          </DeviceOptions>
        </el-select>

        <UiButton size="sm" :variant="autoRefresh ? 'primary' : 'default'" @click="toggleAuto">
          <span class="auto-dot" :class="{ active: autoRefresh }" />
          {{ autoRefresh ? '自动刷新中' : '手动刷新' }}
        </UiButton>

        <UiButton size="sm" :loading="loading" @click="reloadAll">
          <template #icon><el-icon><Refresh /></el-icon></template>
          刷新
        </UiButton>
      </div>
    </div>

    <!-- 流量概览视图 -->
    <template v-if="viewMode === 'wall'">
      <!-- KPI 指标带 -->
      <section class="kpi-grid">
        <div v-for="k in kpis" :key="k.key" class="kpi-card" :class="`tone-${k.tone}`">
          <div class="kpi-label">{{ k.label }}</div>
          <div class="kpi-num">
            <span class="kpi-val">{{ k.display }}</span>
            <span v-if="k.unit" class="kpi-unit">{{ k.unit }}</span>
          </div>
          <div class="kpi-sub">{{ k.sub }}</div>
        </div>
      </section>

      <!-- 主体网格 -->
      <section class="stats-grid">
        <!-- 趋势图 -->
        <UiCard
          class="area-trend"
          title="访问 / 拦截趋势"
          :sub="bucket === 'hour' ? '按小时统计' : '按天统计'"
        >
          <div class="chart-host">
            <VChart v-if="trendOption" :option="trendOption" autoresize />
            <UiEmpty v-else description="暂无趋势数据" />
          </div>
        </UiCard>

        <!-- 拦截最多域名 -->
        <UiCard class="area-blk" title="拦截最多域名" :sub="topBlocked.length ? `Top ${topBlocked.length}` : ''">
          <div v-if="topBlocked.length" class="bars">
            <div v-for="(d, i) in topBlocked" :key="d.domain" class="bar-row">
              <span class="bar-rank is-bad">{{ i + 1 }}</span>
              <div class="bar-main">
                <div class="bar-line">
                  <span class="bar-name" :title="d.domain">{{ d.domain }}</span>
                  <span class="bar-val is-bad">{{ fmt(d.blocked) }}</span>
                </div>
                <div class="bar-track">
                  <div class="bar-fill is-bad" :style="{ width: pct(d.blocked, maxBlocked) + '%' }" />
                </div>
              </div>
            </div>
          </div>
          <UiEmpty v-else description="暂无拦截记录" />
        </UiCard>

        <!-- 访问最多域名 -->
        <UiCard class="area-q" title="访问最多域名" :sub="topQueries.length ? `Top ${topQueries.length}` : ''">
          <div v-if="topQueries.length" class="bars">
            <div v-for="(d, i) in topQueries" :key="d.domain" class="bar-row">
              <span class="bar-rank is-brand">{{ i + 1 }}</span>
              <div class="bar-main">
                <div class="bar-line">
                  <span class="bar-name" :title="d.domain">{{ d.domain }}</span>
                  <span class="bar-val is-brand">{{ fmt(d.queries) }}</span>
                </div>
                <div class="bar-track">
                  <div class="bar-fill is-brand" :style="{ width: pct(d.queries, maxQueries) + '%' }" />
                </div>
              </div>
            </div>
          </div>
          <UiEmpty v-else description="暂无访问数据" />
        </UiCard>

        <!-- 设备活跃排名 -->
        <UiCard
          class="area-dev"
          title="设备活跃排名"
          :sub="deviceId ? '当前为单设备视图' : `${byDevice.length} 台活跃设备`"
        >
          <div class="scroll-box">
            <div v-if="!deviceId && byDevice.length" class="dev-list">
              <div v-for="(d, i) in byDevice" :key="d.device_id" class="dev-row">
                <span class="dev-rank" :class="rankClass(i)">{{ i + 1 }}</span>
                <span class="dev-name" :title="devName(d.device_id)">{{ devName(d.device_id) }}</span>
                <div class="dev-bar">
                  <div class="dev-bar-fill" :style="{ width: pct(d.queries, maxDevQ) + '%' }" />
                </div>
                <span class="dev-q">{{ fmt(d.queries) }}</span>
                <span class="dev-b" :class="{ zero: !d.blocked }">
                  {{ d.blocked ? `拦 ${fmt(d.blocked)}` : '—' }}
                </span>
              </div>
            </div>
            <UiEmpty
              v-else
              :description="deviceId ? '已筛选单台设备，清除设备筛选后可查看设备排名' : '暂无设备访问数据'"
            />
          </div>
        </UiCard>

        <!-- 最近拦截记录 -->
        <UiCard class="area-feed" title="最近拦截记录" sub="客户端上报的最新拦截明细（最多展示 30 条）">
          <div class="scroll-box feed-box">
            <div v-if="recentBlocked.length" class="feed-list">
              <div v-for="r in recentBlocked" :key="r.id" class="feed-row">
                <span class="feed-dot" />
                <time class="feed-time">{{ shortTime(r.ts) }}</time>
                <span class="feed-domain" :title="r.domain">{{ r.domain || '—' }}</span>
                <UiBadge v-if="r.matched_rule" tone="warn" class="feed-rule" :title="r.matched_rule">
                  {{ r.matched_rule }}
                </UiBadge>
                <span class="feed-dev">{{ devName(r.device_id) }}</span>
                <UiBadge tone="muted">{{ r.log_type === 'dns' ? 'DNS' : 'HTTP' }}</UiBadge>
              </div>
            </div>
            <UiEmpty v-else description="暂无拦截记录" />
          </div>
        </UiCard>
      </section>
    </template>

    <!-- 查询日志视图 -->
    <UiCard
      v-else
      title="查询日志"
      sub="查看客户端 DNS 与 HTTP 审计记录，支持按设备、域名与拦截状态筛选并快捷加入规则库"
    >
      <QueryLogPanel />
    </UiCard>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'NgStats' })
import { ref, reactive, computed, onMounted, onActivated, onDeactivated, onBeforeUnmount } from 'vue'
import QueryLogPanel from '@/views/netguard/QueryLogPanel.vue'
import { Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { VChart } from '@/utils/echarts'
import { UiCard, UiButton, UiSegmented, UiBadge, UiEmpty } from '@/components/ui'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { useThemeStore } from '@/stores/theme'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import {
  getNetguardOverview, getNetguardTopDomains, getNetguardTimeseries,
  getNetguardByDevice, getCachedAuditLogs, type CachedAuditRow,
} from '@/api/netguard'
import { createLatestRequest } from '@/utils/latestRequest'

const devices = useDevicesStore()
const themeStore = useThemeStore()
const isLight = computed(() => themeStore.theme !== 'dark')
const reduceMotion =
  typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

const deviceId = ref('')
const sinceHours = ref(24)
const autoRefresh = ref(false)
const loading = ref(false)
const viewMode = ref<'wall' | 'log'>('wall')
let timer: number | undefined
let hasMounted = false

const viewOptions = [
  { label: '流量概览', value: 'wall' },
  { label: '查询日志', value: 'log' },
]

const rangeOptions = [
  { label: '1 小时', value: '1' },
  { label: '24 小时', value: '24' },
  { label: '7 天', value: '168' },
  { label: '30 天', value: '720' },
]

const rangeLabel = computed(
  () => ({ 1: '最近 1 小时', 24: '最近 24 小时', 168: '最近 7 天', 720: '最近 30 天' } as Record<number, string>)[sinceHours.value] || '',
)

const deviceLabel = computed(() => {
  const d = devices.devices.find((x) => x.id === deviceId.value)
  return d ? deviceDisplayName(d) : deviceId.value
})

const headerSubtitle = computed(() => {
  if (viewMode.value === 'log') {
    return '审计日志明细 · 支持按设备、域名与类型筛选并快捷加入规则库'
  }
  return `${deviceId.value ? deviceLabel.value : '全部可见设备'} · ${rangeLabel.value}`
})

const overview = ref<any>(null)
const topQueries = ref<{ domain: string; queries: number; blocked: number }[]>([])
const topBlocked = ref<{ domain: string; queries: number; blocked: number }[]>([])
const series = ref<{ bucket: string; queries: number; blocked: number }[]>([])
const byDevice = ref<any[]>([])
const recentBlocked = ref<CachedAuditRow[]>([])

const bucket = computed<'hour' | 'day'>(() => (sinceHours.value <= 48 ? 'hour' : 'day'))
const maxQueries = computed(() => Math.max(1, ...topQueries.value.map((d) => d.queries)))
const maxBlocked = computed(() => Math.max(1, ...topBlocked.value.map((d) => d.blocked)))
const maxDevQ = computed(() => Math.max(1, ...byDevice.value.map((d) => d.queries)))

// 数字平滑动画
const disp = reactive({ total: 0, blocked: 0, passed: 0, rate: 0, active: 0 })
function animateTo(key: keyof typeof disp, target: number, decimals = 0) {
  if (reduceMotion) {
    disp[key] = target
    return
  }
  const from = disp[key]
  const start = performance.now()
  const dur = 500
  const step = (now: number) => {
    const t = Math.min(1, (now - start) / dur)
    const e = 1 - Math.pow(1 - t, 3)
    const v = from + (target - from) * e
    disp[key] = decimals ? Math.round(v * 100) / 100 : Math.round(v)
    if (t < 1) requestAnimationFrame(step)
  }
  requestAnimationFrame(step)
}

const kpis = computed(() => [
  {
    key: 'total',
    tone: 'brand',
    label: '总查询数',
    unit: '',
    display: fmt(disp.total),
    sub: `去重域名 ${fmt(overview.value?.unique_domains)} 个`,
  },
  {
    key: 'blocked',
    tone: 'bad',
    label: '已拦截',
    unit: '',
    display: fmt(disp.blocked),
    sub: `放行 ${fmt(disp.passed)} 次`,
  },
  {
    key: 'rate',
    tone: 'warn',
    label: '拦截率',
    unit: '%',
    display: (disp.rate ?? 0).toFixed(1),
    sub: '拦截 / 总查询',
  },
  {
    key: 'active',
    tone: 'good',
    label: '活跃设备',
    unit: '台',
    display: fmt(disp.active),
    sub: `当前在线 ${fmt(overview.value?.online_devices)} 台`,
  },
])

function fmt(n: any): string {
  const v = Number(n || 0)
  if (v >= 100000) return (v / 10000).toFixed(0) + '万'
  if (v >= 10000) return (v / 10000).toFixed(1) + '万'
  return v.toLocaleString('en-US')
}

function pct(v: number, max: number): number {
  return Math.max(2, Math.round((v / max) * 100))
}

function rankClass(i: number): string {
  return i < 3 ? 'is-top' : ''
}

function shortTime(s: string): string {
  if (!s) return '--:--:--'
  const i = s.indexOf('T')
  return i >= 0 ? s.slice(i + 1, i + 9) : (s.split(' ')[1] || s).slice(0, 8)
}

function devName(id: string): string {
  const dev = devices.devices.find((d) => d.id === id)
  return dev ? deviceDisplayName(dev) : id
}

function commonParams() {
  return { device_id: deviceId.value || undefined, since_hours: sinceHours.value }
}

const statsGuard = createLatestRequest()
const initGuard = createLatestRequest()

async function reloadAll() {
  const token = statsGuard.next()
  const params = commonParams()
  const curBucket = bucket.value
  const curDeviceId = deviceId.value
  const curSinceHours = sinceHours.value
  loading.value = true
  try {
    const [ov, tq, tb, ts, bd, rb] = await Promise.all([
      getNetguardOverview(params),
      getNetguardTopDomains({ ...params, limit: 8 }),
      getNetguardTopDomains({ ...params, limit: 8, blocked_only: true }),
      getNetguardTimeseries({ ...params, bucket: curBucket }),
      curDeviceId
        ? Promise.resolve({ ok: true, devices: [] })
        : getNetguardByDevice({ since_hours: curSinceHours, limit: 30 }),
      getCachedAuditLogs({ ...params, blocked_only: true, limit: 30 }),
    ])
    if (!statsGuard.isCurrent(token)) return
    overview.value = ov
    animateTo('total', ov.total || 0)
    animateTo('blocked', ov.blocked || 0)
    animateTo('passed', ov.passed || 0)
    animateTo('rate', ov.block_rate || 0, 2)
    animateTo('active', ov.active_devices || 0)
    topQueries.value = tq.domains || []
    topBlocked.value = (tb.domains || []).filter((d) => d.blocked > 0)
    series.value = ts.series || []
    byDevice.value = bd.devices || []
    recentBlocked.value = rb.logs || []
  } catch (e: any) {
    if (!statsGuard.isCurrent(token)) return
    ElMessage.error('加载统计数据失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    if (statsGuard.isCurrent(token)) loading.value = false
  }
}

function setRange(v: number) {
  sinceHours.value = v
  reloadAll()
}

function startAutoTimer() {
  stopAutoTimer()
  if (autoRefresh.value) {
    timer = window.setInterval(() => {
      if (viewMode.value === 'wall') reloadAll()
    }, 30000)
  }
}

function stopAutoTimer() {
  if (timer !== undefined) {
    window.clearInterval(timer)
    timer = undefined
  }
}

function toggleAuto() {
  autoRefresh.value = !autoRefresh.value
  if (autoRefresh.value) startAutoTimer()
  else stopAutoTimer()
}

// 扁平趋势图配置（跟随明暗主题令牌）
const trendOption = computed(() => {
  if (!series.value.length) return null
  const labels = series.value.map((s) =>
    bucket.value === 'hour' ? s.bucket.slice(11) + ':00' : s.bucket.slice(5),
  )
  const p = isLight.value
    ? {
        axis: '#E7EAEF',
        label: '#8A95A5',
        split: '#EEF1F5',
        tipBg: '#FFFFFF',
        tipBorder: '#E7EAEF',
        tipFg: '#19212E',
        legend: '#5C6878',
        brand: '#2E6BE6',
        bad: '#E5484D',
        brandRgba: '46,107,230',
        badRgba: '229,72,77',
      }
    : {
        axis: '#2A3140',
        label: '#7B8696',
        split: '#232A36',
        tipBg: '#171B24',
        tipBorder: '#2A3140',
        tipFg: '#EEF2F8',
        legend: '#9AA6B6',
        brand: '#4C8DFF',
        bad: '#FF6B6F',
        brandRgba: '76,141,255',
        badRgba: '255,107,111',
      }

  const area = (rgb: string) => ({
    type: 'linear',
    x: 0,
    y: 0,
    x2: 0,
    y2: 1,
    colorStops: [
      { offset: 0, color: `rgba(${rgb}, 0.16)` },
      { offset: 1, color: `rgba(${rgb}, 0)` },
    ],
  })

  return {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: p.tipBg,
      borderColor: p.tipBorder,
      borderWidth: 1,
      textStyle: { color: p.tipFg, fontSize: 12 },
      axisPointer: { lineStyle: { color: p.axis } },
    },
    legend: {
      data: ['总查询', '已拦截'],
      right: 4,
      top: 0,
      textStyle: { color: p.legend, fontSize: 12 },
      itemWidth: 14,
      itemHeight: 8,
    },
    grid: { left: 8, right: 14, top: 34, bottom: 6, containLabel: true },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: labels,
      axisLine: { lineStyle: { color: p.axis } },
      axisLabel: { color: p.label, fontSize: 11, hideOverlap: true },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: p.label, fontSize: 11 },
      splitLine: { lineStyle: { color: p.split, type: 'dashed' } },
    },
    series: [
      {
        name: '总查询',
        type: 'line',
        smooth: true,
        showSymbol: false,
        symbolSize: 6,
        lineStyle: { width: 2, color: p.brand },
        itemStyle: { color: p.brand },
        areaStyle: { color: area(p.brandRgba) },
        data: series.value.map((s) => s.queries),
      },
      {
        name: '已拦截',
        type: 'line',
        smooth: true,
        showSymbol: false,
        symbolSize: 6,
        lineStyle: { width: 2, color: p.bad },
        itemStyle: { color: p.bad },
        areaStyle: { color: area(p.badRgba) },
        data: series.value.map((s) => s.blocked),
      },
    ],
  }
})

onMounted(async () => {
  const token = initGuard.next()
  if (!devices.devices.length) {
    try { await devices.fetchDevices() } catch { /* ignored */ }
  }
  if (!initGuard.isCurrent(token)) return
  await reloadAll()
  hasMounted = true
})

onActivated(() => {
  if (!hasMounted) return
  if (viewMode.value === 'wall') reloadAll()
  startAutoTimer()
})

onDeactivated(() => {
  stopAutoTimer()
})

onBeforeUnmount(() => {
  stopAutoTimer()
})
</script>

<style scoped lang="scss">
.ng-stats {
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.stats-bar {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: var(--e1);
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.stats-bar-left,
.stats-bar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.stats-sub {
  font-size: 12.5px;
  color: var(--ink-400);
}

.auto-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ink-400);

  &.active {
    background: var(--good);
  }
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
}

.kpi-card {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: var(--e1);
  padding: 16px 18px;
}

.kpi-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-500);
  margin-bottom: 8px;
}

.kpi-num {
  display: flex;
  align-items: baseline;
  gap: 4px;
}

.kpi-val {
  font-size: clamp(26px, 2.8vw, 34px);
  font-weight: 800;
  line-height: 1.05;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  font-family: var(--font-num);
  color: var(--ink-900);
}

.kpi-card.tone-brand .kpi-val {
  color: var(--brand);
}

.kpi-card.tone-bad .kpi-val {
  color: var(--bad);
}

.kpi-card.tone-warn .kpi-val {
  color: var(--warn);
}

.kpi-card.tone-good .kpi-val {
  color: var(--good);
}

.kpi-unit {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-400);
}

.kpi-sub {
  margin-top: 6px;
  font-size: 12px;
  color: var(--ink-400);
}

.stats-grid {
  display: grid;
  gap: 14px;
  grid-template-columns: 2fr 1fr;
  grid-template-areas:
    'trend blk'
    'q dev'
    'feed feed';
}

.area-trend {
  grid-area: trend;
}
.area-blk {
  grid-area: blk;
}
.area-q {
  grid-area: q;
}
.area-dev {
  grid-area: dev;
}
.area-feed {
  grid-area: feed;
}

.chart-host {
  height: 280px;

  :deep(.echarts) {
    width: 100% !important;
    height: 100% !important;
  }
}

.bars {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.bar-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.bar-rank {
  flex-shrink: 0;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
  display: grid;
  place-items: center;
  font-variant-numeric: tabular-nums;

  &.is-brand {
    color: var(--brand-ink);
    background: var(--brand-soft);
  }

  &.is-bad {
    color: var(--bad);
    background: var(--bad-soft);
  }
}

.bar-main {
  flex: 1;
  min-width: 0;
}

.bar-line {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 5px;
}

.bar-name {
  font-size: 12.5px;
  color: var(--ink-900);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  font-family: Consolas, Menlo, monospace;
}

.bar-val {
  font-size: 12.5px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;

  &.is-brand {
    color: var(--brand);
  }

  &.is-bad {
    color: var(--bad);
  }
}

.bar-track {
  height: 6px;
  background: var(--surface-2);
  border-radius: 4px;
  overflow: hidden;
}

.bar-fill {
  height: 100%;
  border-radius: 4px;
  transition: width 0.45s var(--ease);

  &.is-brand {
    background: var(--brand);
  }

  &.is-bad {
    background: var(--bad);
  }
}

.scroll-box {
  max-height: 280px;
  overflow-y: auto;
}

.feed-box {
  max-height: 260px;
}

.dev-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.dev-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 8px;
  border-radius: 8px;
  transition: background 0.15s;

  &:hover {
    background: var(--surface-2);
  }
}

.dev-rank {
  flex-shrink: 0;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
  display: grid;
  place-items: center;
  color: var(--ink-500);
  background: var(--surface-2);

  &.is-top {
    color: var(--warn);
    background: var(--warn-soft);
  }
}

.dev-name {
  width: 120px;
  flex-shrink: 0;
  font-size: 12.5px;
  color: var(--ink-900);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.dev-bar {
  flex: 1;
  height: 5px;
  background: var(--surface-2);
  border-radius: 3px;
  overflow: hidden;
}

.dev-bar-fill {
  height: 100%;
  background: var(--brand);
  border-radius: 3px;
  transition: width 0.45s var(--ease);
}

.dev-q {
  width: 56px;
  text-align: right;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--ink-900);
  font-variant-numeric: tabular-nums;
}

.dev-b {
  width: 60px;
  text-align: right;
  font-size: 12px;
  color: var(--bad);
  font-variant-numeric: tabular-nums;

  &.zero {
    color: var(--ink-400);
  }
}

.feed-list {
  display: flex;
  flex-direction: column;
}

.feed-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 4px;
  font-size: 12.5px;
  border-bottom: 1px solid var(--line-soft);

  &:last-child {
    border-bottom: none;
  }
}

.feed-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--bad);
  flex-shrink: 0;
}

.feed-time {
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
  width: 64px;
}

.feed-domain {
  color: var(--ink-900);
  font-weight: 600;
  font-family: Consolas, Menlo, monospace;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  flex: 1;
  min-width: 0;
}

.feed-rule {
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex-shrink: 0;
}

.feed-dev {
  color: var(--ink-500);
  font-size: 12px;
  flex-shrink: 0;
  white-space: nowrap;
}

@media (max-width: 1100px) {
  .kpi-grid {
    grid-template-columns: repeat(2, 1fr);
  }

  .stats-grid {
    grid-template-columns: 1fr;
    grid-template-areas:
      'trend'
      'blk'
      'q'
      'dev'
      'feed';
  }
}

@media (max-width: 900px) {
  .kpi-grid {
    gap: 10px;
  }

  .chart-host {
    height: 220px;
  }

  .feed-row {
    flex-wrap: wrap;
    gap: 6px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .bar-fill,
  .dev-bar-fill {
    transition: none !important;
  }
}
</style>
