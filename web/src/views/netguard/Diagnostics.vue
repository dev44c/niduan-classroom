<template>
  <div class="ng-diag">
    <!-- 顶部自检控制卡 -->
    <UiCard
      title="客户端一键自检"
      sub="向目标在线学生机下发端到端自检任务，排查 DNS、代理、证书信任、规则一致性与运行日志"
    >
      <div class="diag-toolbar">
        <el-select
          v-model="deviceId"
          placeholder="选择需要诊断的设备"
          filterable
          :style="{ width: isMobile ? '100%' : '280px' }"
        >
          <DeviceOptions :devices="devices.devices">
            <template #default="{ device }">
              <el-option :value="device.id" :label="deviceDisplayName(device)" />
            </template>
          </DeviceOptions>
        </el-select>

        <UiButton variant="primary" :loading="loading" :disabled="!deviceId" @click="run">
          {{ loading ? '自检运行中（最长约 60 秒）…' : '运行自检' }}
        </UiButton>

        <UiButton :disabled="!report" @click="copyResult">
          <template #icon><el-icon><DocumentCopy /></el-icon></template>
          复制诊断结果
        </UiButton>
      </div>
    </UiCard>

    <!-- 未运行时的引导说明 -->
    <UiCard v-if="!report" title="自检检查项说明">
      <div class="guide-box">
        <p class="guide-lead">选择一台在线设备后点击「运行自检」，客户端会按序执行以下 7 项端到端诊断：</p>
        <ol class="guide-list">
          <li>端口监听检查（本地 DNS / HTTPS 扫描代理 / 拦截提示页）</li>
          <li>系统代理、网卡 DNS 与根证书信任检查</li>
          <li>DNS 多路径探测（本地解析 / 外部 DNS 防绕过 / DoH 直连 / 端到端解析）</li>
          <li>HTTP 经本地代理访问测试与审计日志落盘核验</li>
          <li>HTTPS 盲隧道透传测试（非扫描域名使用源站真实证书，验证不破网）</li>
          <li>HTTPS 深度扫描测试（扫描域名使用内置 CA 解密与脚本注入验证）</li>
          <li>采集客户端内存规则快照与最近 50 行运行日志</li>
        </ol>
        <p class="guide-foot">完成后可点击「复制诊断结果」一键复制纯文本报告，便于快速定位问题。</p>
      </div>
    </UiCard>

    <!-- 自检报告 -->
    <template v-else>
      <div class="result-banner" :class="report.ok ? 'is-ok' : 'is-bad'">
        <div class="result-banner-main">
          <UiBadge :tone="report.ok ? 'ok' : 'bad'">{{ report.ok ? '自检通过' : '发现异常' }}</UiBadge>
          <span class="result-banner-title">
            {{ report.ok ? `所有核心检查项正常（耗时 ${report.elapsed_sec} 秒）` : `存在未通过检查项，请查看下方详情（耗时 ${report.elapsed_sec} 秒）` }}
          </span>
        </div>
        <span class="muted">{{ report.ts }}</span>
      </div>

      <!-- 诊断结论摘要 -->
      <UiCard v-if="report.summary?.length">
        <template #header>
          <div class="card-hd">
            <h2>诊断摘要</h2>
            <UiButton variant="text" size="sm" @click="copyResult">
              <template #icon><el-icon><DocumentCopy /></el-icon></template>
              复制完整结果
            </UiButton>
          </div>
        </template>
        <div class="verdict-list">
          <div v-for="(s, i) in report.summary" :key="i" class="verdict-row">
            <UiBadge :tone="levelTone(s.level)" class="verdict-tag">{{ levelLabel(s.level) }}</UiBadge>
            <span class="verdict-area">{{ s.area }}</span>
            <span class="muted verdict-detail">{{ s.detail }}</span>
          </div>
        </div>
      </UiCard>

      <!-- 端到端探测结果 -->
      <UiCard title="端到端连通与拦截测试">
        <el-table v-if="!isMobile" :data="testRows" size="small" stripe>
          <el-table-column label="检查项" prop="label" min-width="180" />
          <el-table-column label="结论" width="88">
            <template #default="{ row }">
              <UiBadge :tone="row.ok ? 'ok' : 'bad'">{{ row.ok ? '通过' : '失败' }}</UiBadge>
            </template>
          </el-table-column>
          <el-table-column label="诊断详情">
            <template #default="{ row }">
              <code class="mono-muted">{{ row.detail }}</code>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="mobile-card-list">
          <MobileListCard v-for="(row, idx) in testRows" :key="idx">
            <template #title>{{ row.label }}</template>
            <template #status>
              <UiBadge :tone="row.ok ? 'ok' : 'bad'">{{ row.ok ? '通过' : '失败' }}</UiBadge>
            </template>
            <template v-if="row.detail" #extra>
              <code class="mono-muted break">{{ row.detail }}</code>
            </template>
          </MobileListCard>
        </div>
      </UiCard>

      <!-- 子系统运行状态 -->
      <UiCard v-if="subsystemRows.length">
        <template #header>
          <div class="card-hd">
            <h2>子系统启动状态</h2>
            <UiBadge v-if="report.runtime?.degraded" tone="warn">降级运行</UiBadge>
          </div>
        </template>
        <el-table v-if="!isMobile" :data="subsystemRows" size="small" stripe>
          <el-table-column label="子系统" prop="name" width="210" />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <UiBadge :tone="row.ok ? 'ok' : (row.skipped ? 'muted' : 'bad')">
                {{ row.ok ? '正常' : (row.skipped ? '跳过' : '异常') }}
              </UiBadge>
            </template>
          </el-table-column>
          <el-table-column label="详情">
            <template #default="{ row }">
              <code class="mono-muted">{{ row.detail }}</code>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="mobile-card-list">
          <MobileListCard v-for="(row, idx) in subsystemRows" :key="idx">
            <template #title>{{ row.name }}</template>
            <template #status>
              <UiBadge :tone="row.ok ? 'ok' : (row.skipped ? 'muted' : 'bad')">
                {{ row.ok ? '正常' : (row.skipped ? '跳过' : '异常') }}
              </UiBadge>
            </template>
            <template v-if="row.detail" #extra>
              <code class="mono-muted break">{{ row.detail }}</code>
            </template>
          </MobileListCard>
        </div>
      </UiCard>

      <!-- 客户端运行核心状态 -->
      <UiCard title="客户端运行状态">
        <el-descriptions :column="isMobile ? 1 : 3" size="small" border>
          <el-descriptions-item label="运行状态">
            <UiBadge :tone="report.runtime?.running ? 'ok' : 'bad'">
              {{ report.runtime?.running ? '运行中' : '已停止' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="管理员权限">
            <UiBadge :tone="report.runtime?.admin ? 'ok' : 'warn'">
              {{ report.runtime?.admin ? '是' : '否' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="当前规则版本">
            <code class="mono-code">{{ report.runtime?.rules_version || '—' }}</code>
          </el-descriptions-item>
          <el-descriptions-item label="本地 DNS 服务">
            <UiBadge :tone="report.runtime?.dns_on ? 'ok' : 'muted'">
              {{ report.runtime?.dns_on ? '已启用' : '未启用' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="本地代理服务">
            <UiBadge :tone="report.runtime?.proxy_on ? 'ok' : 'muted'">
              {{ report.runtime?.proxy_on ? '已启用' : '未启用' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="拦截页服务">
            <UiBadge :tone="report.runtime?.blockpage_on ? 'ok' : 'muted'">
              {{ report.runtime?.blockpage_on ? '已启用' : '未启用' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="WFP 防绕过防火墙">
            <UiBadge :tone="report.runtime?.wfp_on ? 'ok' : 'muted'">
              {{ report.runtime?.wfp_on ? '已启用' : '未启用' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="当前拦截动作">
            {{ blockActionLabel(report.runtime?.block_action) }}
          </el-descriptions-item>
          <el-descriptions-item label="最近错误">
            <code class="mono-muted">{{ report.runtime?.last_error || '无' }}</code>
          </el-descriptions-item>
        </el-descriptions>
      </UiCard>

      <!-- 端口监听 -->
      <UiCard title="本地端口监听">
        <el-table v-if="!isMobile" :data="report.listeners || []" size="small" stripe>
          <el-table-column label="服务名称" prop="name" />
          <el-table-column label="监听地址" prop="addr" />
          <el-table-column label="监听状态" width="100">
            <template #default="{ row }">
              <UiBadge :tone="row.listening ? 'ok' : 'bad'">
                {{ row.listening ? '监听中' : '未监听' }}
              </UiBadge>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="mobile-card-list">
          <MobileListCard v-for="(row, idx) in report.listeners || []" :key="idx">
            <template #title>{{ row.name }}</template>
            <template #status>
              <UiBadge :tone="row.listening ? 'ok' : 'bad'">
                {{ row.listening ? '监听中' : '未监听' }}
              </UiBadge>
            </template>
            <template #meta>
              <code class="mono-code">{{ row.addr }}</code>
            </template>
          </MobileListCard>
        </div>
      </UiCard>

      <!-- 系统代理 / DNS -->
      <UiCard title="系统代理与网卡 DNS">
        <el-descriptions :column="isMobile ? 1 : 2" size="small" border>
          <el-descriptions-item label="当前用户系统代理开关">
            <UiBadge :tone="report.system_proxy?.hkcu_enable ? 'ok' : 'muted'">
              {{ report.system_proxy?.hkcu_enable ? '已开启' : '未开启' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="系统代理地址">
            <code class="mono-code">{{ report.system_proxy?.hkcu_server || '—' }}</code>
          </el-descriptions-item>
          <el-descriptions-item label="代理绕过列表" :span="2">
            <code class="mono-muted break">{{ report.system_proxy?.hkcu_override || '—' }}</code>
          </el-descriptions-item>
          <el-descriptions-item label="WinHTTP 系统级代理" :span="2">
            <pre class="code-pre">{{ report.system_proxy?.winhttp || '—' }}</pre>
          </el-descriptions-item>
          <el-descriptions-item label="各网卡 DNS 配置" :span="2">
            <pre class="code-pre">{{ JSON.stringify(report.system_proxy?.dns_by_interface || {}, null, 2) }}</pre>
          </el-descriptions-item>
        </el-descriptions>
      </UiCard>

      <!-- CA 证书信任 -->
      <UiCard title="根证书（CA）信任状态">
        <el-descriptions :column="isMobile ? 1 : 2" size="small" border>
          <el-descriptions-item label="根证书已写入 Windows 受信任库">
            <UiBadge :tone="report.ca_trust?.root_installed_in_system ? 'ok' : 'warn'">
              {{ report.ca_trust?.root_installed_in_system ? '已信任' : '未写入' }}
            </UiBadge>
          </el-descriptions-item>
          <el-descriptions-item label="根证书指纹">
            <code class="mono-code">{{ report.ca_trust?.root_thumbprint || '—' }}</code>
          </el-descriptions-item>
          <el-descriptions-item label="Firefox 证书信任策略" :span="2">
            <pre class="code-pre">{{ JSON.stringify(report.ca_trust?.firefox || {}, null, 2) }}</pre>
          </el-descriptions-item>
        </el-descriptions>
      </UiCard>

      <!-- 规则一致性检查（本地数据库 vs 内存引擎） -->
      <UiCard>
        <template #header>
          <div class="card-hd">
            <h2>规则加载核验（本地数据库 vs 内存引擎）</h2>
            <UiBadge v-if="rulesMismatch" tone="bad">不一致：内存引擎未加载最新规则</UiBadge>
            <UiBadge v-else tone="ok">一致</UiBadge>
          </div>
        </template>

        <el-descriptions :column="isMobile ? 2 : 4" size="small" border title="客户端本地数据库缓存">
          <el-descriptions-item label="拦截域名">{{ report.rules?.db?.block ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="放行白名单">{{ report.rules?.db?.allow ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="深度扫描域名">{{ report.rules?.db?.scan ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="网页关键词">{{ report.rules?.db?.keyword ?? '—' }}</el-descriptions-item>
        </el-descriptions>

        <el-descriptions
          :column="isMobile ? 2 : 4"
          size="small"
          border
          title="内存引擎实际生效统计"
          style="margin-top: 12px"
        >
          <el-descriptions-item label="引擎规则版本">
            <code class="mono-code">{{ report.rules?.engine?.version || '—' }}</code>
          </el-descriptions-item>
          <el-descriptions-item label="精确拦截域名">{{ report.rules?.engine?.block_exact ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="通配/后缀拦截">{{ report.rules?.engine?.block_suffix ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="正则拦截域名">{{ report.rules?.engine?.block_regex ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="精确路径拦截">{{ report.rules?.engine?.block_path_exact ?? 0 }}</el-descriptions-item>
          <el-descriptions-item label="通配路径拦截">{{ report.rules?.engine?.block_path_suffix ?? 0 }}</el-descriptions-item>
          <el-descriptions-item label="正则路径拦截">{{ report.rules?.engine?.block_path_regex ?? 0 }}</el-descriptions-item>
          <el-descriptions-item label="放行白名单（合计）">{{ engineAllowCount }}</el-descriptions-item>
          <el-descriptions-item label="深度扫描（含子域）">{{ report.rules?.engine?.scan_suffix ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="深度扫描（精确）">{{ report.rules?.engine?.scan_exact ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="深度扫描（正则）">{{ report.rules?.engine?.scan_regex ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="全量扫描模式">
            {{ report.rules?.engine?.scan_all ? '已开启' : '未开启' }}
          </el-descriptions-item>
          <el-descriptions-item label="网址关键词">{{ report.rules?.engine?.kw_url ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="标题关键词">{{ report.rules?.engine?.kw_title ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="正文关键词">{{ report.rules?.engine?.kw_body ?? '—' }}</el-descriptions-item>
        </el-descriptions>

        <div v-if="report.rules?.db?.scan_sample?.length" class="sample-block">
          <div class="sample-label">深度扫描域名样本：</div>
          <div class="sample-tags">
            <UiBadge v-for="(p, i) in report.rules.db.scan_sample" :key="`s${i}`" tone="brand">
              {{ p.pattern }}
            </UiBadge>
          </div>
        </div>

        <div v-if="report.rules?.db?.block_sample?.length" class="sample-block">
          <div class="sample-label">拦截域名样本：</div>
          <div class="sample-tags">
            <UiBadge v-for="(p, i) in report.rules.db.block_sample" :key="`b${i}`" tone="muted">
              {{ p.pattern }}（{{ layerLabel(p.layer) }}）
            </UiBadge>
          </div>
        </div>

        <div v-if="report.rules?.db?.keyword_sample?.length" class="sample-block">
          <div class="sample-label">网页关键词样本：</div>
          <div class="sample-tags">
            <UiBadge v-for="(k, i) in report.rules.db.keyword_sample" :key="`k${i}`" tone="muted">
              {{ k.keyword }}（{{ matchTypeLabel(k.match_type) }}）
            </UiBadge>
          </div>
        </div>
      </UiCard>

      <!-- 客户端本地审计日志 -->
      <UiCard title="客户端本地审计日志">
        <el-descriptions :column="isMobile ? 1 : 2" size="small" border style="margin-bottom: 12px">
          <el-descriptions-item label="日志总条数">{{ report.audit_stats?.total ?? 0 }}</el-descriptions-item>
          <el-descriptions-item label="按类型分布">
            <code class="mono-code">{{ formatByKind(report.audit_stats?.by_kind) }}</code>
          </el-descriptions-item>
        </el-descriptions>

        <div v-if="report.audit_stats?.recent_domains?.length" class="sample-block" style="margin-bottom: 12px">
          <div class="sample-label">
            最近 30 分钟捕获到 {{ report.audit_stats.recent_domains.length }} 个域名（HTTPS 经代理解析记为 HTTP；DNS 捕获非代理应用与缓存未命中）：
          </div>
          <div class="sample-tags">
            <UiBadge
              v-for="(d, i) in report.audit_stats.recent_domains"
              :key="`rd${i}`"
              :tone="d.blocked ? 'bad' : (d.kind === 'dns' ? 'muted' : 'ok')"
            >
              {{ d.domain }} ×{{ d.count }}
            </UiBadge>
          </div>
        </div>

        <el-table v-if="!isMobile" :data="report.audit_stats?.recent || []" size="small" stripe>
          <el-table-column prop="ts" label="时间" width="185" />
          <el-table-column label="类型" width="70">
            <template #default="{ row }">{{ (row.kind || '').toUpperCase() }}</template>
          </el-table-column>
          <el-table-column prop="domain" label="域名" min-width="180" show-overflow-tooltip />
          <el-table-column prop="url" label="网址" min-width="220" show-overflow-tooltip />
          <el-table-column label="拦截状态" width="90">
            <template #default="{ row }">
              <UiBadge v-if="row.blocked" tone="bad">已拦截</UiBadge>
              <span v-else class="muted">放行</span>
            </template>
          </el-table-column>
          <el-table-column label="命中规则" min-width="140">
            <template #default="{ row }">
              <span v-if="row.matched_keyword" class="muted">关键词：{{ row.matched_keyword }}</span>
              <span v-else-if="row.matched_rule" class="muted">规则：{{ row.matched_rule }}</span>
              <span v-else class="muted">—</span>
            </template>
          </el-table-column>
        </el-table>

        <div v-else class="mobile-card-list">
          <MobileListCard
            v-for="(row, idx) in report.audit_stats?.recent || []"
            :key="`${row.ts}-${idx}`"
          >
            <template #title>{{ row.domain || row.url || '—' }}</template>
            <template #status>
              <UiBadge v-if="row.blocked" tone="bad">已拦截</UiBadge>
              <UiBadge v-else tone="muted">放行</UiBadge>
            </template>
            <template #meta>
              <span>{{ row.ts }}</span>
              <span>{{ (row.kind || '').toUpperCase() }}</span>
              <span v-if="row.matched_keyword">关键词：{{ row.matched_keyword }}</span>
              <span v-else-if="row.matched_rule">规则：{{ row.matched_rule }}</span>
            </template>
            <template v-if="row.url" #extra>
              <code class="mono-muted break">{{ row.url }}</code>
            </template>
          </MobileListCard>
        </div>
      </UiCard>

      <!-- 客户端运行日志尾部 -->
      <UiCard :title="`客户端运行日志（netguard.log 最近 ${(report.recent_log_tail || []).length} 行）`">
        <pre class="logtail">{{ (report.recent_log_tail || []).join('\n') || '（暂无日志）' }}</pre>
      </UiCard>
    </template>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'NgDiagnostics' })
import { ref, onMounted, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { DocumentCopy } from '@element-plus/icons-vue'
import { useIsMobile } from '@/utils/responsive'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { runDeviceSelfTest } from '@/api/netguard'
import { createLatestRequest } from '@/utils/latestRequest'
import { UiCard, UiButton, UiBadge } from '@/components/ui'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'

const isMobile = useIsMobile(900)
const devices = useDevicesStore()
const deviceId = ref('')
const loading = ref(false)
const report = ref<any>(null)

const engineAllowCount = computed(() => {
  const e = report.value?.rules?.engine
  if (!e) return '—'
  return (e.allow_exact ?? 0) + (e.allow_suffix ?? 0) + (e.allow_regex ?? 0)
})

const rulesMismatch = computed(() => {
  const r = report.value?.rules
  if (!r?.db || !r?.engine) return false
  const dbBlock = (r.db.block ?? 0) | 0
  const dbAllow = (r.db.allow ?? 0) | 0
  const dbKw = (r.db.keyword ?? 0) | 0
  const engBlock =
    (r.engine.block_exact ?? 0) +
    (r.engine.block_suffix ?? 0) +
    (r.engine.block_regex ?? 0) +
    (r.engine.block_path_exact ?? 0) +
    (r.engine.block_path_suffix ?? 0) +
    (r.engine.block_path_regex ?? 0)
  const engAllow =
    (r.engine.allow_exact ?? 0) +
    (r.engine.allow_suffix ?? 0) +
    (r.engine.allow_regex ?? 0)
  const engKw =
    (r.engine.kw_url ?? 0) +
    (r.engine.kw_title ?? 0) +
    (r.engine.kw_body ?? 0)
  return engBlock < dbBlock || engAllow < dbAllow || (dbKw > 0 && engKw === 0)
})

function levelTone(level?: string): 'ok' | 'warn' | 'bad' {
  if (level === 'ok') return 'ok'
  if (level === 'warn') return 'warn'
  return 'bad'
}

function levelLabel(level?: string): string {
  if (level === 'ok') return '通过'
  if (level === 'warn') return '警告'
  return '失败'
}

function blockActionLabel(act?: string): string {
  const map: Record<string, string> = {
    show_page: '显示拦截页',
    close_tab: '关闭标签页',
    close_browser: '关闭浏览器',
    redirect: '重定向',
  }
  return map[act || ''] || act || '—'
}

function layerLabel(layer?: string): string {
  if (layer === 'global') return '全部设备'
  if (layer === 'group') return '分组'
  if (layer === 'device') return '单台设备'
  return layer || '—'
}

function matchTypeLabel(mt?: string): string {
  const map: Record<string, string> = {
    any: '网址 + 网页标题',
    url: '仅网址',
    title: '仅网页标题',
    body: '网页正文',
  }
  return map[mt || 'any'] || mt || '网址 + 网页标题'
}

function formatByKind(byKind?: Record<string, number>): string {
  if (!byKind || !Object.keys(byKind).length) return '暂无'
  return Object.entries(byKind)
    .map(([k, v]) => `${k.toUpperCase()}: ${v} 条`)
    .join(' · ')
}

const subsystemRows = computed(() => {
  const subs = report.value?.runtime?.subsystems
  if (!subs || typeof subs !== 'object') return []
  const labels: Record<string, string> = {
    dns: '本地 DNS 服务 (127.0.0.1:53)',
    proxy: 'HTTPS 内容扫描代理 (127.0.0.1:8899)',
    blockpage: '拦截提示页服务 (127.0.0.1:80/443)',
    ca_generate: '根证书生成',
    ca_trust: '根证书信任（系统与 Firefox）',
    system_dns: '系统 DNS 接管',
    wfp: 'WFP 防绕过防火墙',
    system_proxy: '系统代理配置（当前用户）',
    audit: '审计日志写入',
    stats: '统计数据聚合',
  }
  return Object.entries(subs).map(([k, v]: [string, any]) => ({
    name: labels[k] || k,
    ok: !!v?.ok,
    skipped: v?.skipped || '',
    detail:
      v?.error || v?.skipped
        ? `${v?.error || ''}${v?.skipped ? `（${v.skipped}）` : ''}`
        : JSON.stringify(Object.fromEntries(Object.entries(v || {}).filter(([kk]) => kk !== 'ok'))),
  }))
})

const testRows = computed(() => {
  if (!report.value?.tests) return []
  const t = report.value.tests
  return [
    {
      label: 'DNS 引导解析（本机 :53 → dns.alidns.com）',
      ok: t.dns_bootstrap_path?.ok,
      detail: bootstrapDetail(t.dns_bootstrap_path),
    },
    {
      label: '外部 DNS 防绕过（直连 8.8.8.8 应被拦）',
      ok: t.dns_raw_upstream?.ok,
      detail: rawUpstreamDetail(t.dns_raw_upstream),
    },
    {
      label: 'DoH 上游直连（httpx → dns.alidns.com）',
      ok: t.dns_doh_direct?.ok,
      detail: dohDirectDetail(t.dns_doh_direct),
    },
    {
      label: 'DNS 端到端解析（本机 :53 → example.com）',
      ok: t.dns_resolve?.ok,
      detail: dnsDetail(t.dns_resolve),
    },
    {
      label: 'HTTP 经本地代理访问（example.com）',
      ok: t.http_via_proxy?.ok,
      detail: httpDetail(t.http_via_proxy),
    },
    {
      label: 'HTTPS 盲隧道透传（非扫描域名不破网）',
      ok: t.https_tunnel?.ok,
      detail: tunnelDetail(t.https_tunnel),
    },
    {
      label: 'HTTPS 深度扫描（扫描域名 CA 与注入）',
      ok: t.https_mitm_scan?.ok || !!t.https_mitm_scan?.skipped,
      detail: mitmScanDetail(t.https_mitm_scan),
    },
    {
      label: '网页关键词拦截（访问含关键词网址应被拦）',
      ok: t.keyword_block?.ok || !!t.keyword_block?.skipped,
      detail: keywordBlockDetail(t.keyword_block),
    },
  ]
})

function dnsDetail(t: any): string {
  if (!t) return '—'
  if (t.ok) {
    return `响应码=${t.rcode} 解析结果=${(t.ips || []).join(',') || '（无）'}（${t.elapsed_sec}s）`
  }
  return `错误：${t.error || '（未知）'}（${t.elapsed_sec ?? '?'}s）`
}

function bootstrapDetail(t: any): string {
  if (!t) return '—'
  if (t.ok) {
    return `域名=${t.host} → ${(t.ips || []).join(',') || '（空答）'}（${t.elapsed_sec}s）`
  }
  return `${t.host} 失败：${t.error}；本地 DNS 可能未绑定 :53、网卡未指向 127.0.0.1 或防火墙拦截回环`
}

function rawUpstreamDetail(t: any): string {
  if (!t) return '—'
  if (t.ok) return `${t.upstream} 已被拦截（防绕过已生效）`
  return `${t.upstream} 可直连 → ${(t.ips || []).join(',') || '（无）'}；学生可能通过手动修改 DNS 绕过`
}

function dohDirectDetail(t: any): string {
  if (!t) return '—'
  if (t.ok) {
    return `${t.url} 状态码=${t.status} 字节=${t.resp_bytes}（${t.elapsed_sec}s）`
  }
  return `${t.url} 失败：${t.error}（${t.elapsed_sec ?? '?'}s）`
}

function httpDetail(t: any): string {
  if (!t) return '—'
  if (t.note?.startsWith('proxy blocked')) {
    return `被规则拦截：${t.note}（审计条数=${t.audit_rows}）`
  }
  const base = `状态码=${t.status} 响应长度=${t.content_length} 审计条数=${t.audit_rows}`
  return t.note ? `${base}（${t.note}）` : base
}

function tunnelDetail(t: any): string {
  if (!t) return '—'
  const base = `状态码=${t.status} 注入脚本=${t.injected_script ? '是' : '否'} 审计条数=${t.audit_rows}`
  return t.note ? `${base}（${t.note}）` : base
}

function mitmScanDetail(t: any): string {
  if (!t) return '—'
  if (t.skipped) return `跳过：${t.skipped}`
  const base = `主机=${t.host} 状态码=${t.status} 注入脚本=${t.injected_script ? '是' : '否'} 证书错误=${t.ssl_error || '无'}`
  return t.note ? `${base}（${t.note}）` : base
}

function keywordBlockDetail(t: any): string {
  if (!t) return '—'
  if (t.skipped) return `跳过：${t.skipped}`
  const base = `关键词=${t.keyword} 主机=${t.host} 状态码=${t.status}`
  return t.note ? `${base}（${t.note}）` : base
}

const diagGuard = createLatestRequest()
const initGuard = createLatestRequest()

watch(deviceId, () => {
  diagGuard.invalidate()
  loading.value = false
  report.value = null
})

async function run() {
  if (!deviceId.value) {
    diagGuard.invalidate()
    loading.value = false
    ElMessage.warning('请先选择一台设备')
    return
  }
  const token = diagGuard.next()
  const targetDeviceId = deviceId.value
  loading.value = true
  report.value = null
  try {
    const res: any = await runDeviceSelfTest(targetDeviceId)
    if (!diagGuard.isCurrent(token)) return
    const rep = res?.report || {}
    report.value = rep
    if (rep.ok) {
      ElMessage.success('自检通过')
    } else {
      ElMessage.error('自检存在未通过项，请查看诊断详情')
    }
  } catch (e: any) {
    if (!diagGuard.isCurrent(token)) return
    ElMessage.error(`自检调用失败：${e?.response?.data?.detail || e?.message || e}`)
  } finally {
    if (diagGuard.isCurrent(token)) loading.value = false
  }
}

function buildFallbackText(): string {
  const r = report.value || {}
  const lines: string[] = []
  lines.push(`=== NetGuard 客户端自检 (${r.ok ? 'PASS' : 'FAIL'}, ${r.elapsed_sec}s) @ ${r.ts} ===`)
  for (const row of testRows.value) {
    lines.push(`- ${row.label}: ${row.ok ? 'OK' : 'FAIL'} // ${row.detail}`)
  }
  lines.push('\n[原始 JSON]')
  lines.push(JSON.stringify(r, null, 2))
  return lines.join('\n')
}

async function copyResult() {
  if (!report.value) return
  const text = report.value.text || buildFallbackText()
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    ElMessage.success('已复制完整诊断结果，可直接粘贴发送')
  } catch (e: any) {
    ElMessage.error('复制失败：' + (e?.message || e))
  }
}

onMounted(async () => {
  const token = initGuard.next()
  if (!devices.devices.length) {
    try { await devices.fetchDevices() } catch { /* ignored */ }
  }
  if (!initGuard.isCurrent(token)) return
  if (!deviceId.value && devices.devices.length) {
    const preferred =
      devices.devices.find((d) => d.online && !d.is_bigscreen) ||
      devices.devices.find((d) => !d.is_bigscreen) ||
      devices.devices[0]
    if (preferred) deviceId.value = preferred.id
  }
})
</script>

<style scoped lang="scss">
.ng-diag {
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.diag-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.guide-box {
  color: var(--ink-600);
  font-size: 13px;
  line-height: 1.7;
}

.guide-lead {
  margin: 0 0 8px;
  color: var(--ink-700);
  font-weight: 500;
}

.guide-list {
  margin: 0 0 10px 20px;
  padding: 0;
}

.guide-foot {
  margin: 0;
  font-size: 12.5px;
  color: var(--ink-400);
}

.result-banner {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 13px 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;

  &.is-ok {
    border-color: color-mix(in srgb, var(--good) 40%, var(--line));
    background: var(--good-soft);
  }

  &.is-bad {
    border-color: color-mix(in srgb, var(--bad) 40%, var(--line));
    background: var(--bad-soft);
  }
}

.result-banner-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.result-banner-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;

  h2 {
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    color: var(--ink-900);
  }
}

.verdict-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.verdict-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 0;
  border-bottom: 1px solid var(--line-soft);

  &:last-child {
    border-bottom: none;
  }
}

.verdict-tag {
  min-width: 52px;
  justify-content: center;
  flex: none;
}

.verdict-area {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
  min-width: 160px;
}

.verdict-detail {
  flex: 1;
}

.muted {
  color: var(--ink-400);
  font-size: 12px;
}

.mono-code {
  font-family: Consolas, Menlo, monospace;
  font-size: 12px;
  color: var(--ink-900);
}

.mono-muted {
  font-family: Consolas, Menlo, monospace;
  font-size: 12px;
  color: var(--ink-500);
}

.break {
  word-break: break-all;
}

.code-pre {
  margin: 0;
  font-family: Consolas, Menlo, monospace;
  font-size: 12px;
  color: var(--ink-600);
  white-space: pre-wrap;
  overflow-x: auto;
}

.sample-block {
  margin-top: 12px;
}

.sample-label {
  font-size: 12px;
  color: var(--ink-500);
  margin-bottom: 6px;
}

.sample-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.logtail {
  margin: 0;
  max-height: 420px;
  overflow: auto;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  padding: 10px 12px;
  border-radius: 8px;
  font-family: Consolas, Menlo, monospace;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--ink-700);
  white-space: pre-wrap;
}

@media (max-width: 900px) {
  .diag-toolbar {
    flex-direction: column;
    align-items: stretch;

    :deep(.ui-btn) {
      width: 100%;
    }
  }

  .verdict-row {
    flex-wrap: wrap;
  }

  .verdict-area {
    min-width: 0;
  }

  .verdict-detail {
    flex: 1 1 100%;
  }

  .logtail {
    max-height: 320px;
  }
}

.mobile-card-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
</style>
