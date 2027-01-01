<template>
  <div class="attendance-overview-tab">
    <!-- Filter bar -->
    <UiToolbar>
      <template #filters>
        <el-form
          :model="form"
          :inline="!isMobile"
          :label-position="isMobile ? 'top' : 'right'"
          class="ov-filter-form"
          @submit.prevent="handleQuery"
        >
          <template v-if="isMobile">
            <div class="date-pair">
              <el-form-item label="开始日期">
                <el-date-picker
                  v-model="form.startDate"
                  type="date"
                  value-format="YYYY-MM-DD"
                  placeholder="开始日期"
                  :disabled-date="disableStartDate"
                  style="width: 100%"
                />
              </el-form-item>
              <el-form-item label="结束日期">
                <el-date-picker
                  v-model="form.endDate"
                  type="date"
                  value-format="YYYY-MM-DD"
                  placeholder="结束日期"
                  :disabled-date="disableEndDate"
                  style="width: 100%"
                />
              </el-form-item>
            </div>
          </template>
          <el-form-item v-else label="日期范围">
            <el-date-picker
              v-model="dateRangeModel"
              type="daterange"
              value-format="YYYY-MM-DD"
              range-separator="至"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              style="width: 260px"
            />
          </el-form-item>
          <div class="ov-filter-actions">
            <UiButton @click="handleReset">重置</UiButton>
            <UiButton variant="primary" :loading="loading" @click="handleQuery">查询</UiButton>
          </div>
        </el-form>
      </template>
    </UiToolbar>

    <!-- KPI row -->
    <div v-loading="loading">
      <UiStatGrid :cols="4">
        <UiStat
          :value="totals.rate"
          unit="%"
          label="平均出勤率"
          :tone="totals.rate >= 90 ? 'good' : totals.rate < 60 && totals.rosterTotal > 0 ? 'bad' : 'default'"
        />
        <UiStat
          :value="totals.sessions"
          :label="`课次 · ${groups.length} 个班级`"
        />
        <UiStat
          :value="totals.nonPresent"
          :label="`累计非已签到 · 含未签到、缺勤、迟到、请假、早退`"
          :tone="totals.nonPresent ? 'bad' : 'default'"
        />
        <UiStat
          :value="totals.watch"
          label="需关注学生 · 非已签到次数较多"
          :tone="totals.watch ? 'bad' : 'default'"
        />
      </UiStatGrid>
    </div>

    <div class="ov-grid">
      <!-- 出勤构成 donut -->
      <UiCard title="出勤构成">
        <div v-loading="loading" class="donut-block">
          <template v-if="donutTotal > 0">
            <div class="donut-center">
              <svg width="160" height="160" viewBox="0 0 160 160" class="donut-svg">
                <circle cx="80" cy="80" r="64" fill="none" stroke="var(--bg-hover)" stroke-width="18" />
                <circle
                  v-for="(s, i) in donutSegments" :key="i"
                  cx="80" cy="80" r="64" fill="none" :stroke="s.c" stroke-width="18"
                  :stroke-dasharray="s.dash" :stroke-dashoffset="s.offset"
                />
              </svg>
              <div class="donut-ov"><b>{{ donutTotal }}</b><span>人次</span></div>
            </div>
            <div class="donut-legend">
              <i v-for="d in composition" :key="d.label" :style="{ '--c': d.c }">
                {{ d.label }}<b>{{ d.n }}</b>
              </i>
            </div>
          </template>
          <el-empty v-else :image-size="60" description="暂无数据" />
        </div>
      </UiCard>

      <!-- 各班出勤率 bars -->
      <UiCard title="各班出勤率">
        <div v-loading="loading" class="bars">
          <div v-for="g in classBars" :key="g.key" class="barrow">
            <span class="bar-name" :title="g.key">{{ g.key }}</span>
            <div class="track"><i :style="{ width: pct(g.attendance_rate) + '%', background: rateColor(pct(g.attendance_rate)) }"></i></div>
            <b>{{ pct(g.attendance_rate) }}%</b>
          </div>
          <el-empty v-if="classBars.length === 0" :image-size="60" description="暂无数据" />
        </div>
      </UiCard>
    </div>

    <div class="ov-grid">
      <!-- 常缺勤名单（点击学生 → 学生考勤标签自动填充并查询） -->
      <UiCard title="需关注学生">
        <div v-loading="loading" class="abs-list">
          <div
            v-for="a in chronicAbsentees"
            :key="a.student_id"
            class="abs abs--clickable"
            title="查看该生的考勤历史"
            @click="emit('open-student', a.student_id)"
          >
            <div class="abs-ava">{{ (a.student_name || a.student_id).slice(0, 1) }}</div>
            <div>
              <div class="abs-nm">{{ a.student_name || a.student_id }}</div>
              <div class="abs-id">{{ a.student_id }}</div>
            </div>
            <div class="abs-cnt">{{ a.non_present_count }} 次非已签到</div>
            <el-icon class="abs-go"><ArrowRight /></el-icon>
          </div>
          <el-empty v-if="chronicAbsentees.length === 0" :image-size="60" description="暂无需关注学生" />
        </div>
      </UiCard>

      <!-- 补课完成率 -->
      <UiCard title="补课完成率">
        <div v-loading="loading" class="makeup-block">
          <div class="makeup-ring-row">
            <div class="big-pct" :style="{ color: makeupPercentage >= 100 ? 'var(--success)' : 'var(--accent)' }">
              {{ makeupPercentage }}%
            </div>
            <div class="makeup-meta">
              <div><b>{{ makeup.made_up }}</b> 已补课</div>
              <div class="muted">共需补课 {{ makeup.missed_total }} 人次</div>
            </div>
          </div>
          <UiProgressBar class="makeup-progress" :value="makeupPercentage" :stroke-width="10" tone="brand" />
          <div class="muted makeup-hint" v-if="makeup.missed_total === 0">暂无需补课记录</div>
        </div>
      </UiCard>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowRight } from '@element-plus/icons-vue'
import { getAttendanceOverview, type OverviewGroup } from '@/api/classSession'
import { createLatestRequest } from '@/utils/latestRequest'
import { useIsMobile } from '@/utils/responsive'

// 点击常缺勤学生 → 父容器切到「学生考勤」标签并填充查询
const emit = defineEmits<{ 'open-student': [studentId: string] }>()
import UiToolbar from '@/components/ui/UiToolbar.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiStatGrid from '@/components/ui/UiStatGrid.vue'
import UiStat from '@/components/ui/UiStat.vue'
import UiCard from '@/components/ui/UiCard.vue'
import { UiProgressBar } from '@/components/ui'

const isMobile = useIsMobile(900)
const form = reactive({ startDate: '', endDate: '' })
const dateRangeModel = computed<[string, string] | null>({
  get: (): [string, string] | null =>
    (form.startDate && form.endDate ? [form.startDate, form.endDate] : null),
  set: (val: [string, string] | null) => {
    form.startDate = val?.[0] || ''
    form.endDate = val?.[1] || ''
  },
})
function parseLocalDay(iso: string): number {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, (m || 1) - 1, d || 1).getTime()
}
function disableStartDate(date: Date): boolean {
  return Boolean(form.endDate) && date.getTime() > parseLocalDay(form.endDate)
}
function disableEndDate(date: Date): boolean {
  return Boolean(form.startDate) && date.getTime() < parseLocalDay(form.startDate)
}
const loading = ref(false)

const groups = ref<OverviewGroup[]>([])
const chronicAbsentees = ref<{ student_id: string; student_name: string; absent_count: number; non_present_count: number }[]>([])
const makeup = ref<{ missed_total: number; made_up: number }>({ missed_total: 0, made_up: 0 })

// ── 聚合 ────────────────────────────────────────────────────────────────────
function sumOf(key: keyof OverviewGroup): number {
  return groups.value.reduce((s, g) => s + (Number(g[key]) || 0), 0)
}

const totals = computed(() => {
  const rosterTotal = sumOf('roster_total')
  const present = sumOf('present')
  const makeupN = sumOf('makeup')
  return {
    rosterTotal,
    present,
    rate: rosterTotal ? Math.round(((present + makeupN) / rosterTotal) * 100) : 0,
    sessions: sumOf('session_count'),
    nonPresent: rosterTotal - present - makeupN,
    late: sumOf('late'),
    leave: sumOf('leave'),
    watch: chronicAbsentees.value.length,
  }
})

const composition = computed(() => {
  return [
    { label: '已签到', c: 'var(--success)', n: sumOf('present') },
    { label: '迟到', c: 'var(--warning)', n: sumOf('late') },
    { label: '早退', c: '#f0a45d', n: sumOf('early_leave') },
    { label: '请假', c: 'var(--accent)', n: sumOf('leave') },
    { label: '缺勤', c: 'var(--danger)', n: sumOf('absent') },
    { label: '未签到', c: 'var(--ink-400)', n: sumOf('pending') },
    { label: '补课', c: '#7c8cff', n: sumOf('makeup') },
  ].filter((d) => d.n > 0)
})

const donutTotal = computed(() => composition.value.reduce((s, d) => s + d.n, 0))
const donutSegments = computed(() => {
  const total = donutTotal.value || 1
  const C = 2 * Math.PI * 64
  let off = 0
  return composition.value.map((d) => {
    const frac = d.n / total
    const seg = {
      c: d.c,
      dash: `${(frac * C).toFixed(1)} ${(C - frac * C).toFixed(1)}`,
      offset: (-off * C).toFixed(1),
    }
    off += frac
    return seg
  })
})

const classBars = computed(() => [...groups.value].sort((a, b) => b.attendance_rate - a.attendance_rate))

const makeupPercentage = computed(() => {
  if (!makeup.value.missed_total) return 0
  return Math.round((makeup.value.made_up / makeup.value.missed_total) * 100)
})

// ── Helpers ─────────────────────────────────────────────────────────────────
function pct(rate: number): number {
  return Math.round(rate * 100)
}
function rateColor(p: number): string {
  if (p >= 90) return 'var(--success)'
  if (p >= 60) return 'var(--accent)'
  return 'var(--danger)'
}

// ── Actions ─────────────────────────────────────────────────────────────────
const overviewGuard = createLatestRequest()

async function handleQuery() {
  const token = overviewGuard.next()
  loading.value = true
  try {
    const params: Parameters<typeof getAttendanceOverview>[0] = {}
    if (form.startDate) params.start_date = `${form.startDate}T00:00:00`
    if (form.endDate) params.end_date = `${form.endDate}T23:59:59`
    const res = await getAttendanceOverview(params)
    if (!overviewGuard.isCurrent(token)) return
    groups.value = res.groups
    chronicAbsentees.value = res.chronic_absentees
    makeup.value = res.makeup
  } catch (e: unknown) {
    if (!overviewGuard.isCurrent(token)) return
    const msg = e instanceof Error ? e.message : String(e)
    ElMessage.error(`查询失败：${msg}`)
  } finally {
    if (overviewGuard.isCurrent(token)) {
      loading.value = false
    }
  }
}

function handleReset() {
  overviewGuard.invalidate()
  loading.value = false
  form.startDate = ''
  form.endDate = ''
  groups.value = []
  chronicAbsentees.value = []
  makeup.value = { missed_total: 0, made_up: 0 }
}

onMounted(() => {
  handleQuery()
})
</script>

<style scoped>
.attendance-overview-tab { padding: 0; display: flex; flex-direction: column; gap: 16px; }

.ov-filter-form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  width: 100%;
}
.ov-filter-form :deep(.el-form-item) {
  margin-bottom: 0;
  margin-right: 0;
}
.ov-filter-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.date-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  width: 100%;
}
@media (max-width: 480px) {
  .date-pair { grid-template-columns: 1fr; }
}

.ov-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
@media (max-width: 900px) {
  .ov-grid { grid-template-columns: 1fr; }
  .ov-filter-form { flex-direction: column; align-items: stretch; }
  .ov-filter-actions { width: 100%; }
}

/* donut */
.donut-block { display: flex; flex-direction: column; align-items: center; min-height: 200px; justify-content: center; }
.donut-center { position: relative; width: 160px; height: 160px; }
.donut-svg { transform: rotate(-90deg); }
.donut-ov { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; }
.donut-ov b { font-size: 30px; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1; }
.donut-ov span { font-size: 12px; color: var(--ink-400); margin-top: 4px; }
.donut-legend { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 18px; width: 100%; margin-top: 18px; }
.donut-legend i { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--ink-400); font-style: normal; }
.donut-legend i::before { content: ""; width: 9px; height: 9px; border-radius: 3px; background: var(--c); flex: none; }
.donut-legend b { margin-left: auto; color: var(--ink-900); font-variant-numeric: tabular-nums; }

/* bars */
.bars { display: flex; flex-direction: column; gap: 13px; min-height: 120px; }
.barrow { display: grid; grid-template-columns: 110px 1fr 46px; align-items: center; gap: 12px; font-size: 13px; }
.bar-name { color: var(--ink-400); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.track { height: 9px; border-radius: 9px; background: var(--bg-hover); overflow: hidden; }
.track i { display: block; height: 100%; border-radius: 9px; background: var(--accent); transition: width .5s ease; }
.barrow b { text-align: right; font-variant-numeric: tabular-nums; }

/* absentees */
.abs-list { display: flex; flex-direction: column; gap: 2px; min-height: 120px; }
.abs { display: flex; align-items: center; gap: 11px; padding: 9px 6px; border-radius: 8px; }
.abs:hover { background: var(--bg-hover); }
.abs--clickable { cursor: pointer; }
.abs-go { font-size: 13px; color: var(--ink-400); margin-left: 6px; opacity: 0; transition: opacity .15s; flex: none; }
.abs--clickable:hover .abs-go { opacity: 1; }
.abs-ava { width: 32px; height: 32px; border-radius: 9px; display: grid; place-items: center; font-size: 13px; font-weight: 600; background: color-mix(in oklch, var(--danger), transparent 84%); color: var(--danger); flex: none; }
.abs-nm { font-size: 13.5px; font-weight: 500; }
.abs-id { font-size: 11.5px; color: var(--ink-400); }
.abs-cnt { margin-left: auto; font-size: 12.5px; color: var(--danger); font-weight: 600; font-variant-numeric: tabular-nums; }

/* makeup */
.makeup-block { padding: 6px 0; }
.makeup-ring-row { display: flex; align-items: center; gap: 18px; }
.big-pct { font-size: 40px; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1; }
.makeup-meta div { font-size: 13px; }
.makeup-meta b { font-size: 17px; font-variant-numeric: tabular-nums; }
.makeup-progress { margin-top: 12px; }
.makeup-hint { margin-top: 10px; font-size: 13px; }
.muted { color: var(--ink-400); }

@media (max-width: 900px), (hover: none), (pointer: coarse) {
  .abs-go { opacity: 1; }
}
</style>
