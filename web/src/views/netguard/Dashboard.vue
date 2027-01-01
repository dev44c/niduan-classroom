<template>
  <div class="ng-control">
    <!-- 1. 全局管控总开关（单一数据源：layer='global'，绝不覆盖分组/设备单独设置） -->
    <UiCard
      title="全局管控总开关"
      sub="控制「全部设备（默认）」的启停状态，不会覆盖分组或单台设备的单独设置"
    >
      <UiStatGrid :cols="isMobile ? 2 : 4" class="master-stats">
        <UiStat label="在线学生机" :value="onlineStudentCount" unit="台" />
        <UiStat
          label="全局默认状态"
          :value="enableInfo.global_enabled ? '已开启' : '已停用'"
          :tone="enableInfo.global_enabled ? 'good' : 'default'"
        />
        <UiStat label="单独开关设置" :value="overrideRows.length" unit="项" />
        <UiStat label="当前规则版本" :value="shortVersion" />
      </UiStatGrid>

      <div class="master-action-bar">
        <div class="master-action-left">
          <UiButton
            variant="primary"
            :disabled="!auth.isAdmin || enableInfo.global_enabled"
            :loading="busyGlobal"
            @click="setGlobalEnabled(true)"
          >
            开启全局管控
          </UiButton>
          <UiButton
            variant="danger"
            :disabled="!auth.isAdmin || !enableInfo.global_enabled"
            :loading="busyGlobal"
            @click="setGlobalEnabled(false)"
          >
            停用全局管控
          </UiButton>
          <UiButton :loading="busySync" @click="syncAllOnline">
            通知在线设备重新同步
          </UiButton>
        </div>

        <div class="master-action-right">
          <button
            v-if="overrideRows.length > 0"
            type="button"
            class="override-pill-btn"
            @click="overridesDialogOpen = true"
          >
            <span class="ov-dot" />
            {{ overrideRows.length }} 项单独设置 · 管理 / 恢复继承
          </button>
        </div>
      </div>

      <div v-if="!auth.isAdmin" class="role-hint">
        当前为教师账号，全局总开关与全局默认设置仅管理员可修改；您可在「管控规则」中调整所管理分组或设备的独立开关与规则，并在下方使用考试锁网与临时放行。
      </div>

      <!-- 规则概览入口（替代原重复的扫描域名标签器与快速黑名单） -->
      <div class="rules-bridge-bar">
        <div class="rules-bridge-stats">
          <span class="bridge-label">规则库概览</span>
          <span class="bridge-item">拦截域名 <strong>{{ store.blockRules.length }}</strong></span>
          <span class="bridge-sep">·</span>
          <span class="bridge-item">放行白名单 <strong>{{ store.allowRules.length }}</strong></span>
          <span class="bridge-sep">·</span>
          <span class="bridge-item">深度扫描域名 <strong>{{ store.scanRules.length }}</strong></span>
          <span class="bridge-sep">·</span>
          <span class="bridge-item">网页关键词 <strong>{{ store.keywords.length }}</strong></span>
        </div>
        <UiButton size="sm" @click="goToScopeRules">
          前往「管控规则」管理域名与关键词
        </UiButton>
      </div>
    </UiCard>

    <!-- 2. 拦截动作与内容扫描设置 -->
    <UiCard
      title="拦截动作与内容扫描设置"
      sub="配置命中规则时的学生端响应方式、防绕过防火墙与 HTTPS 扫描范围"
    >
      <el-form
        :label-position="isMobile ? 'top' : 'right'"
        :label-width="isMobile ? 'auto' : '128px'"
        class="block-form"
        style="max-width: 820px"
      >
        <el-form-item label="拦截动作">
          <el-radio-group v-model="form.block_action" :disabled="!auth.isAdmin">
            <el-radio value="show_page">显示拦截页</el-radio>
            <el-radio value="close_tab">关闭标签页</el-radio>
            <el-radio value="close_browser">关闭浏览器</el-radio>
            <el-radio value="redirect">重定向</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="form.block_action === 'redirect'" label="重定向网址">
          <el-input
            v-model="form.block_redirect_url"
            :disabled="!auth.isAdmin"
            placeholder="https://..."
            style="max-width: 440px"
          />
        </el-form-item>

        <el-form-item v-if="form.block_action === 'show_page'" label="自定义拦截页">
          <div class="custom-html-editor">
            <div class="che-pane">
              <el-input
                v-model="form.block_custom_html"
                :disabled="!auth.isAdmin"
                type="textarea"
                :rows="12"
                resize="vertical"
                spellcheck="false"
                placeholder="留空则使用默认拦截页。支持完整 HTML；可用占位符 {{url}}（被拦截网址）、{{host}}（被拦截域名），客户端渲染时自动替换。"
                class="che-input"
              />
              <span class="field-hint">
                支持 <code v-pre>{{url}}</code> / <code v-pre>{{host}}</code> 占位符 · 留空使用默认拦截页 · 上限 256KB
              </span>
            </div>
            <div class="che-pane">
              <div class="che-preview-label">实时预览</div>
              <iframe class="che-preview" :srcdoc="previewHtml" sandbox="" />
            </div>
          </div>
        </el-form-item>

        <el-form-item label="WFP 防绕过">
          <div class="inline-field">
            <el-switch v-model="form.wfp_enabled" :disabled="!auth.isAdmin" />
            <span class="field-hint">
              启用 Windows 防火墙（WFP）防绕过：阻止学生私改系统 DNS、直连外部 DoH/DoT，并封堵浏览器 QUIC（UDP 443）绕过代理，不影响正常 HTTP/HTTPS 上网。
            </span>
          </div>
        </el-form-item>

        <el-form-item label="全量扫描（实验）">
          <div class="scan-all-control">
            <div class="inline-field">
              <el-switch v-model="form.scan_all" :disabled="!auth.isAdmin" />
              <span class="field-hint is-danger">
                高风险：开启后会对几乎所有 HTTPS 站点执行 MITM 解密扫描（关键词在全网生效），而非仅扫描「深度扫描域名」。内置安全名单与放行白名单会自动直连，但仍可能导致个别网站/客户端异常或变慢，建议仅按需临时开启。
              </span>
            </div>

            <el-collapse class="bypass-collapse">
              <el-collapse-item :name="1">
                <template #title>
                  <span class="bypass-title">
                    内置安全名单 · {{ scanBypassDomains.length }} 个域名
                    <span class="bypass-sub">（全量扫描时始终直连、不解密，内置不可删）</span>
                  </span>
                </template>
                <div class="bypass-list">
                  <UiBadge v-for="d in scanBypassDomains" :key="d" tone="muted">{{ d }}</UiBadge>
                  <span v-if="!scanBypassDomains.length" class="field-hint">加载中…</span>
                </div>
                <div class="field-hint bypass-foot">
                  均包含其全部子域（如 <code>microsoft.com</code> 覆盖 <code>update.microsoft.com</code>），涵盖系统更新、支付银行、证书校验等关键通道。如需额外放过其它站点，请前往「管控规则 → 放行白名单」添加。
                </div>
              </el-collapse-item>
            </el-collapse>
          </div>
        </el-form-item>

        <div v-if="form.scan_all" class="warn-callout">
          全量扫描已开启：若发现部分网站或程序访问异常，请前往「管控规则 → 放行白名单」添加对应域名即可恢复直连，或关闭本开关回到选择性扫描。
        </div>

        <el-form-item>
          <div class="form-btn-row">
            <UiButton variant="primary" :disabled="!auth.isAdmin" :loading="busySave" @click="saveSettings">
              保存设置并同步
            </UiButton>
            <UiButton @click="loadSettings">重置</UiButton>
          </div>
        </el-form-item>
      </el-form>
    </UiCard>

    <!-- 3. 浏览器内置小游戏拦截 -->
    <UiCard
      title="浏览器内置小游戏拦截"
      sub="通过本地组策略关闭浏览器内置离线游戏页，保存后自动通知在线设备（离线设备上线补发），需重启浏览器生效"
    >
      <div class="info-callout">
        <code>edge://surf</code> 与 <code>chrome://dino</code> 属于浏览器本地内置页面，不经过网络请求，DNS 与网页关键词规则对它们无效；启用下方策略后将通过浏览器组策略直接禁用。
      </div>
      <el-form
        :label-position="isMobile ? 'top' : 'right'"
        :label-width="isMobile ? 'auto' : '150px'"
        class="block-form"
        style="max-width: 640px"
      >
        <el-form-item label="禁用 Edge 冲浪">
          <div class="inline-field">
            <el-switch v-model="games.edge_surf" :disabled="!auth.isAdmin" />
            <span class="field-hint"><code>edge://surf</code></span>
          </div>
        </el-form-item>
        <el-form-item label="禁用 Chrome 恐龙">
          <div class="inline-field">
            <el-switch v-model="games.chrome_dino" :disabled="!auth.isAdmin" />
            <span class="field-hint"><code>chrome://dino</code>（含断网彩蛋）</span>
          </div>
        </el-form-item>
        <el-form-item>
          <div class="form-btn-row">
            <UiButton variant="primary" :disabled="!auth.isAdmin" :loading="busyGames" @click="saveGames">
              保存并下发
            </UiButton>
            <UiButton @click="loadGames">重置</UiButton>
          </div>
        </el-form-item>
      </el-form>
    </UiCard>

    <!-- 4. 考试锁网模式 -->
    <UiCard
      v-if="canExam"
      title="考试锁网模式"
      sub="考试期间仅允许访问下方白名单域名，其余网络请求全部拦截；可按分组或单台设备下发"
    >
      <el-form
        :label-position="isMobile ? 'top' : 'right'"
        :label-width="isMobile ? 'auto' : '128px'"
        class="block-form"
        style="max-width: 760px"
      >
        <el-form-item label="考试标题">
          <el-input v-model="examForm.title" placeholder="例如：期中英语上机考试" />
        </el-form-item>
        <el-form-item label="允许的域名">
          <el-input
            v-model="examForm.allowedText"
            type="textarea"
            :rows="3"
            placeholder="每行一个域名，例如：&#10;exam.school.edu.cn&#10;*.cnki.net"
          />
        </el-form-item>
        <el-form-item label="考试时长（分）">
          <el-input-number v-model="examForm.durationMinutes" :min="5" :max="720" />
        </el-form-item>
        <el-form-item label="WFP 防绕过">
          <el-switch v-model="examForm.wfp" />
        </el-form-item>
        <el-form-item label="目标分组">
          <el-select
            v-model="examForm.groupIds"
            multiple
            filterable
            collapse-tags
            collapse-tags-tooltip
            placeholder="选择参与考试的分组（可与设备组合）"
            style="width: 100%"
          >
            <el-option
              v-for="g in groups"
              :key="g.id"
              :value="g.id"
              :label="`${g.name}（${g.device_count} 台）`"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="目标设备">
          <el-select
            v-model="examForm.deviceIds"
            multiple
            filterable
            collapse-tags
            collapse-tags-tooltip
            placeholder="选择单台设备（可选，与上方分组取并集）"
            style="width: 100%"
          >
            <DeviceOptions :devices="devices.devices">
              <template #default="{ device }">
                <el-option :value="device.id" :label="deviceDisplayName(device)" />
              </template>
            </DeviceOptions>
          </el-select>
        </el-form-item>
        <el-form-item>
          <div class="form-btn-row">
            <UiButton variant="primary" :loading="busyExam" @click="startExamSession">开始考试锁网</UiButton>
            <UiButton :loading="busyExamList" @click="loadActiveExams">刷新会话</UiButton>
          </div>
        </el-form-item>
      </el-form>

      <el-table v-if="activeExams.length && !isMobile" :data="activeExams" stripe size="small" class="scene-table">
        <el-table-column prop="id" label="ID" width="68" />
        <el-table-column prop="title" label="考试标题" min-width="160" />
        <el-table-column prop="started_at" label="开始时间" width="180" />
        <el-table-column prop="duration_minutes" label="时长（分）" width="96" />
        <el-table-column label="目标范围" width="140">
          <template #default="{ row }">
            {{ formatExamTargets(row) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="96" align="right">
          <template #default="{ row }">
            <el-popconfirm title="确定立即结束该考试锁网会话吗？" @confirm="endExamSession(row.id)">
              <template #reference>
                <UiButton variant="danger" size="sm" :loading="examRowBusy.isBusy(row.id)">结束</UiButton>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>

      <div v-else-if="activeExams.length" class="mobile-card-list scene-table">
        <MobileListCard v-for="row in activeExams" :key="row.id">
          <template #title>{{ row.title }}</template>
          <template #meta>
            <span>#{{ row.id }}</span>
            <span v-if="row.started_at">{{ row.started_at }}</span>
            <span>{{ row.duration_minutes }} 分钟</span>
            <span>{{ formatExamTargets(row) }}</span>
          </template>
          <template #actions>
            <el-popconfirm title="确定立即结束该考试锁网会话吗？" @confirm="endExamSession(row.id)">
              <template #reference>
                <UiButton variant="danger" size="sm" :loading="examRowBusy.isBusy(row.id)">结束</UiButton>
              </template>
            </el-popconfirm>
          </template>
        </MobileListCard>
      </div>
    </UiCard>

    <!-- 5. 临时放行 -->
    <UiCard
      title="临时放行"
      sub="为教学演示或临时查资料短暂放行指定域名，到期后自动失效恢复拦截"
    >
      <div class="temp-form-grid">
        <el-input v-model="tempForm.domain" placeholder="放行域名，如 docs.python.org" clearable />
        <div class="temp-duration">
          <el-input-number v-model="tempForm.duration_minutes" :min="1" :max="1440" />
          <span class="unit-text">分钟</span>
        </div>
        <el-input v-model="tempForm.reason" placeholder="原因备注（可选）" clearable />
        <el-select
          v-model="tempForm.group_ids"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          placeholder="目标分组（留空则不限分组）"
        >
          <el-option
            v-for="g in groups"
            :key="g.id"
            :value="g.id"
            :label="`${g.name}（${g.device_count} 台）`"
          />
        </el-select>
        <el-select
          v-model="tempForm.device_ids"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          placeholder="留空则对全部设备生效"
        >
          <DeviceOptions :devices="devices.devices">
            <template #default="{ device }">
              <el-option :value="device.id" :label="deviceDisplayName(device)" />
            </template>
          </DeviceOptions>
        </el-select>
        <div class="temp-actions">
          <UiButton variant="primary" :loading="busyTemp" @click="addTempAllow">创建临时放行</UiButton>
          <UiButton :loading="busyTempList" @click="loadTempAllow">刷新</UiButton>
        </div>
      </div>

      <div class="temp-scope-tip">
        目标分组与目标设备均留空时，将对<strong>全部设备</strong>生效（非管理员教师请至少选择一个分组或设备）。
      </div>

      <el-table v-if="tempRows.length && !isMobile" :data="tempRows" stripe size="small" class="scene-table">
        <el-table-column prop="domain" label="域名" min-width="160">
          <template #default="{ row }"><code class="mono-code">{{ row.domain }}</code></template>
        </el-table-column>
        <el-table-column label="生效范围" width="150">
          <template #default="{ row }">{{ formatTempScope(row) }}</template>
        </el-table-column>
        <el-table-column prop="reason" label="原因" min-width="120" show-overflow-tooltip />
        <el-table-column prop="expires_at" label="过期时间" width="180" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <UiBadge v-if="row.revoked" tone="bad">已撤销</UiBadge>
            <UiBadge v-else-if="row.expired" tone="muted">已过期</UiBadge>
            <UiBadge v-else tone="ok">生效中</UiBadge>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="96" align="right">
          <template #default="{ row }">
            <UiButton
              variant="text"
              size="sm"
              style="color: var(--bad)"
              :loading="tempRowBusy.isBusy(row.id)"
              @click="revokeTemp(row)"
            >
              {{ !row.revoked && !row.expired ? '撤销' : '删除' }}
            </UiButton>
          </template>
        </el-table-column>
      </el-table>

      <div v-else-if="tempRows.length" class="mobile-card-list scene-table">
        <MobileListCard v-for="row in tempRows" :key="row.id">
          <template #title><code class="mono-code">{{ row.domain }}</code></template>
          <template #status>
            <UiBadge v-if="row.revoked" tone="bad">已撤销</UiBadge>
            <UiBadge v-else-if="row.expired" tone="muted">已过期</UiBadge>
            <UiBadge v-else tone="ok">生效中</UiBadge>
          </template>
          <template #meta>
            <span>{{ formatTempScope(row) }}</span>
            <span v-if="row.reason">{{ row.reason }}</span>
            <span v-if="row.expires_at">过期：{{ row.expires_at }}</span>
          </template>
          <template #actions>
            <UiButton
              variant="text"
              size="sm"
              style="color: var(--bad)"
              :loading="tempRowBusy.isBusy(row.id)"
              @click="revokeTemp(row)"
            >
              {{ !row.revoked && !row.expired ? '撤销' : '删除' }}
            </UiButton>
          </template>
        </MobileListCard>
      </div>
    </UiCard>

    <!-- 单独开关覆盖管理弹窗 -->
    <ControlOverridesDialog
      v-model="overridesDialogOpen"
      :rows="overrideRows"
      :busy="busyResetOverrides"
      @reset-targets="onResetOverrideTargets"
      @reset-all="onResetAllOverrides"
    />
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'NgControl' })
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useIsMobile } from '@/utils/responsive'
import { useAuthStore } from '@/stores/auth'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { getGroups, type GroupItem } from '@/api/groups'
import { useNetGuardStore } from '@/stores/netguard'
import { useLicenseStore } from '@/stores/license'
import {
  pushRules,
  getEnableOverrides, setEnableOverride, resetEnableOverrides,
  getSettings, setSettings, getScanBypass,
  getBrowserGames, setBrowserGames,
  startExam, endExam, listActiveExams,
  createTempAllow, listTempAllow, revokeTempAllow,
  type BlockAction, type EnableOverrideRow,
} from '@/api/netguard'
import { UiStatGrid, UiStat, UiCard, UiButton, UiBadge } from '@/components/ui'
import ControlOverridesDialog, { type OverrideRow } from '@/components/control/ControlOverridesDialog.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useBusyIds } from '@/composables/useBusyIds'
import { createLatestRequest } from '@/utils/latestRequest'

const router = useRouter()
const isMobile = useIsMobile(900)
const auth = useAuthStore()
const devices = useDevicesStore()
const store = useNetGuardStore()
const lic = useLicenseStore()

const groups = ref<GroupItem[]>([])
const enableInfo = ref<{ global_enabled: boolean; overrides: EnableOverrideRow[] }>({
  global_enabled: false,
  overrides: [],
})

const busyGlobal = ref(false)
const busySync = ref(false)
const busySave = ref(false)
const busyGames = ref(false)
const busyExam = ref(false)
const busyTemp = ref(false)
const busyExamList = ref(false)
const busyTempList = ref(false)
const overridesDialogOpen = ref(false)
const busyResetOverrides = ref(false)

const examRowBusy = useBusyIds()
const tempRowBusy = useBusyIds()

const onlineStudentCount = computed(() =>
  devices.devices.filter((d) => d.online && !d.is_bigscreen).length,
)
const canExam = computed(() => lic.hasFeature('netguard.exam_mode'))

const form = reactive({
  block_action: 'show_page' as BlockAction,
  block_redirect_url: '',
  block_custom_html: '',
  wfp_enabled: true,
  scan_all: false,
  rules_version: '',
})
const scanAllWasOn = ref(false)
const scanBypassDomains = ref<string[]>([])

const shortVersion = computed(() =>
  form.rules_version ? form.rules_version.slice(0, 8) : '—',
)

const previewHtml = computed(() => {
  const html = form.block_custom_html?.trim()
  if (!html) {
    return '<!doctype html><html><body style="margin:0;display:flex;align-items:center;justify-content:center;height:100vh;font-family:sans-serif;color:#909399;background:#f5f7fa;">留空 — 将使用默认拦截页</body></html>' // intentional light: block-page preview iframe content
  }
  return html
    .replace(/\{\{url\}\}/g, 'https://example.com/blocked-page')
    .replace(/\{\{host\}\}/g, 'example.com')
})

const games = reactive({ edge_surf: false, chrome_dino: false })

const examForm = reactive({
  title: '',
  allowedText: '',
  durationMinutes: 60,
  wfp: true,
  groupIds: [] as number[],
  deviceIds: [] as string[],
})
const activeExams = ref<any[]>([])

const tempForm = reactive({
  domain: '',
  reason: '',
  duration_minutes: 30,
  group_ids: [] as number[],
  device_ids: [] as string[],
})
const tempRows = ref<any[]>([])

const visibleGroupIdSet = computed(() => new Set(groups.value.map((g) => String(g.id))))
const visibleDeviceIdSet = computed(() => new Set(devices.devices.map((d) => d.id)))

const overrideRows = computed<OverrideRow[]>(() => {
  const list: OverrideRow[] = []
  for (const o of enableInfo.value.overrides) {
    if (o.layer !== 'group' && o.layer !== 'device') continue
    if (!auth.isAdmin) {
      if (o.layer === 'group' && !visibleGroupIdSet.value.has(o.target_id)) continue
      if (o.layer === 'device' && !visibleDeviceIdSet.value.has(o.target_id)) continue
    }
    let name = o.target_id
    let sub = ''
    if (o.layer === 'group') {
      const g = groups.value.find((x) => String(x.id) === o.target_id)
      name = g ? g.name : `分组 #${o.target_id}`
      if (g) sub = `${g.device_count} 台设备`
    } else {
      const d = devices.devices.find((x) => x.id === o.target_id)
      name = d ? deviceDisplayName(d) : o.target_id
      const parts: string[] = []
      if (d?.group_name) parts.push(d.group_name)
      if (d?.ip) parts.push(d.ip)
      sub = parts.join(' · ')
    }
    list.push({
      layer: o.layer,
      target_id: o.target_id,
      name,
      sub,
      stateText: o.enabled ? '单独开启' : '单独停用',
      tone: o.enabled ? 'ok' : 'bad',
      updated_at: o.updated_at,
    })
  }
  return list
})

function parseList(s: string): any[] {
  try {
    const arr = JSON.parse(s || '[]')
    return Array.isArray(arr) ? arr : []
  } catch {
    return []
  }
}

function formatExamTargets(row: any): string {
  const gids = parseList(row.target_group_ids)
  const dids = parseList(row.target_device_ids)
  const parts: string[] = []
  if (gids.length) parts.push(`${gids.length} 个分组`)
  if (dids.length) parts.push(`${dids.length} 台设备`)
  return parts.join(' / ') || '0 台'
}

function formatTempScope(row: any): string {
  const gids = parseList(row.target_group_ids)
  const dids = parseList(row.target_device_ids)
  if (!gids.length && !dids.length) return '全部设备'
  const parts: string[] = []
  if (gids.length) parts.push(`${gids.length} 个分组`)
  if (dids.length) parts.push(`${dids.length} 台设备`)
  return parts.join(' / ')
}

function goToScopeRules() {
  router.push('/netguard/scope')
}

const initGuard = createLatestRequest()
const enableGuard = createLatestRequest()
const settingsGuard = createLatestRequest()
const gamesGuard = createLatestRequest()
const examListGuard = createLatestRequest()
const tempAllowGuard = createLatestRequest()
const scanBypassGuard = createLatestRequest()
let hasMounted = false

async function loadEnable() {
  const token = enableGuard.next()
  try {
    const res: any = await getEnableOverrides()
    if (!enableGuard.isCurrent(token)) return
    if (res.ok) {
      enableInfo.value = {
        global_enabled: !!res.global_enabled,
        overrides: res.overrides || [],
      }
    }
  } catch { /* ignored */ }
}

async function setGlobalEnabled(enabled: boolean) {
  if (!auth.isAdmin || busyGlobal.value) return
  busyGlobal.value = true
  try {
    await setEnableOverride({ layer: 'global', target_id: '', enabled })
    await loadEnable()
    ElMessage.success(
      enabled
        ? '已开启全局管控，正在通知在线设备同步（未改动单独设置的分组或设备）'
        : '已停用全局管控，正在通知在线设备同步（未改动单独设置的分组或设备）',
    )
  } catch (e: any) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message || e))
    await loadEnable()
  } finally {
    busyGlobal.value = false
  }
}

async function syncAllOnline() {
  if (busySync.value) return
  busySync.value = true
  try {
    if (auth.isAdmin) {
      await pushRules({})
    } else {
      const gids = groups.value.map((g) => g.id)
      const dids = devices.devices.map((d) => d.id)
      await pushRules(gids.length ? { group_ids: gids } : { device_ids: dids })
    }
    ElMessage.success('已通知在线设备同步（离线设备上线后自动拉取）')
  } catch (e: any) {
    ElMessage.error('通知同步失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busySync.value = false
  }
}

async function onResetOverrideTargets(targets: Array<{ layer: 'group' | 'device'; target_id: string }>) {
  if (!targets.length || busyResetOverrides.value) return
  busyResetOverrides.value = true
  try {
    await resetEnableOverrides({ targets })
    await loadEnable()
    ElMessage.success('已恢复继承，正在通知在线设备同步')
    if (overrideRows.value.length === 0) overridesDialogOpen.value = false
  } catch (e: any) {
    ElMessage.error('恢复继承失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busyResetOverrides.value = false
  }
}

async function onResetAllOverrides(scopeArg: 'all' | 'groups' | 'devices') {
  if (busyResetOverrides.value) return
  busyResetOverrides.value = true
  try {
    if (auth.isAdmin) {
      await resetEnableOverrides({ scope: scopeArg })
    } else {
      const targets = overrideRows.value
        .filter((r) => scopeArg === 'all' || (scopeArg === 'groups' ? r.layer === 'group' : r.layer === 'device'))
        .map((r) => ({ layer: r.layer, target_id: r.target_id }))
      if (targets.length) await resetEnableOverrides({ targets })
    }
    await loadEnable()
    ElMessage.success('已全部恢复继承，正在通知在线设备同步')
    if (overrideRows.value.length === 0) overridesDialogOpen.value = false
  } catch (e: any) {
    ElMessage.error('恢复继承失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busyResetOverrides.value = false
  }
}

async function loadSettings() {
  const token = settingsGuard.next()
  try {
    const res: any = await getSettings()
    if (!settingsGuard.isCurrent(token)) return
    if (res.ok) {
      form.block_action = res.block_action
      form.block_redirect_url = res.block_redirect_url
      form.block_custom_html = res.block_custom_html ?? ''
      form.wfp_enabled = res.wfp_enabled
      form.scan_all = res.scan_all ?? false
      scanAllWasOn.value = form.scan_all
      form.rules_version = res.rules_version
    }
  } catch { /* ignored */ }
}

async function saveSettings() {
  if (!auth.isAdmin || busySave.value) return
  if (form.scan_all && !scanAllWasOn.value) {
    try {
      await ElMessageBox.confirm(
        '开启「全量扫描」后，代理会对几乎所有 HTTPS 网站执行 MITM 解密，可能导致部分网站或客户端出现证书错误、WebSocket 失效或变慢。内置安全名单与放行白名单会被跳过，但仍可能影响其它站点。确定开启吗？',
        '高风险实验功能',
        {
          type: 'warning',
          confirmButtonText: '我已知晓，开启',
          cancelButtonText: '取消',
          confirmButtonClass: 'el-button--danger',
        },
      )
    } catch {
      return
    }
  }
  settingsGuard.invalidate()
  busySave.value = true
  try {
    await setSettings({
      block_action: form.block_action,
      block_redirect_url: form.block_redirect_url,
      block_custom_html: form.block_custom_html,
      wfp_enabled: form.wfp_enabled,
      scan_all: form.scan_all,
    })
    ElMessage.success('已保存，正在通知在线设备同步')
    await loadSettings()
  } catch (e: any) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busySave.value = false
  }
}

async function loadGames() {
  const token = gamesGuard.next()
  try {
    const res: any = await getBrowserGames()
    if (!gamesGuard.isCurrent(token)) return
    if (res.ok && res.policy) {
      games.edge_surf = !!res.policy.edge_surf
      games.chrome_dino = !!res.policy.chrome_dino
    }
  } catch { /* ignored */ }
}

async function saveGames() {
  if (!auth.isAdmin || busyGames.value) return
  gamesGuard.invalidate()
  busyGames.value = true
  try {
    await setBrowserGames({ edge_surf: games.edge_surf, chrome_dino: games.chrome_dino })
    ElMessage.success('已保存并通知在线设备同步（需重启浏览器生效）')
  } catch (e: any) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busyGames.value = false
  }
}

async function startExamSession() {
  const allowed = examForm.allowedText.split('\n').map((s) => s.trim()).filter(Boolean)
  if (!examForm.groupIds.length && !examForm.deviceIds.length) {
    ElMessage.warning('请至少选择一个目标分组或设备')
    return
  }
  busyExam.value = true
  try {
    const res: any = await startExam({
      title: examForm.title,
      group_ids: examForm.groupIds,
      device_ids: examForm.deviceIds,
      allowed_domains: allowed,
      duration_minutes: examForm.durationMinutes,
      wfp: examForm.wfp,
    })
    if (res.ok) {
      ElMessage.success(`考试锁网会话 #${res.session_id} 已启动`)
      await loadActiveExams()
    }
  } catch (e: any) {
    ElMessage.error('启动考试模式失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busyExam.value = false
  }
}

async function endExamSession(id: number) {
  await examRowBusy.run(id, async () => {
    try {
      await endExam(id)
      ElMessage.success('已结束考试锁网并通知设备恢复')
      await loadActiveExams()
    } catch (e: any) {
      ElMessage.error('结束失败：' + (e?.response?.data?.detail || e?.message || e))
    }
  })
}

async function loadActiveExams() {
  if (!canExam.value) return
  const token = examListGuard.next()
  busyExamList.value = true
  try {
    const res: any = await listActiveExams()
    if (!examListGuard.isCurrent(token)) return
    activeExams.value = res?.sessions || []
  } catch { /* ignored */ }
  finally {
    if (examListGuard.isCurrent(token)) busyExamList.value = false
  }
}

async function addTempAllow() {
  const dom = tempForm.domain.trim()
  if (!dom) {
    ElMessage.warning('请输入需要临时放行的域名')
    return
  }
  if (!auth.isAdmin && !tempForm.group_ids.length && !tempForm.device_ids.length) {
    ElMessage.warning('教师账号请至少选择一个目标分组或设备')
    return
  }
  busyTemp.value = true
  try {
    await createTempAllow({
      domain: dom,
      reason: tempForm.reason.trim(),
      duration_minutes: tempForm.duration_minutes,
      group_ids: tempForm.group_ids,
      device_ids: tempForm.device_ids,
    })
    ElMessage.success('已创建临时放行，正在通知在线设备同步')
    tempForm.domain = ''
    tempForm.reason = ''
    await loadTempAllow()
  } catch (e: any) {
    ElMessage.error('创建失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    busyTemp.value = false
  }
}

async function revokeTemp(row: any) {
  const isActive = !row.revoked && !row.expired
  await tempRowBusy.run(row.id, async () => {
    try {
      await revokeTempAllow(row.id)
      ElMessage.success(isActive ? '已撤销临时放行并通知在线设备同步' : '已删除过期/撤销记录')
      await loadTempAllow()
    } catch (e: any) {
      ElMessage.error('操作失败：' + (e?.response?.data?.detail || e?.message || e))
    }
  })
}

async function loadTempAllow() {
  const token = tempAllowGuard.next()
  busyTempList.value = true
  try {
    const res: any = await listTempAllow()
    if (!tempAllowGuard.isCurrent(token)) return
    tempRows.value = res?.rules || []
  } catch { /* ignored */ }
  finally {
    if (tempAllowGuard.isCurrent(token)) busyTempList.value = false
  }
}

async function loadScanBypass() {
  const token = scanBypassGuard.next()
  try {
    const res: any = await getScanBypass()
    if (!scanBypassGuard.isCurrent(token)) return
    if (res.ok) scanBypassDomains.value = res.domains || []
  } catch { /* ignored */ }
}

async function refreshAll() {
  const token = initGuard.next()
  try {
    const [, g]: any[] = await Promise.all([devices.fetchDevices(), getGroups()])
    if (!initGuard.isCurrent(token)) return
    groups.value = g?.groups || []
  } catch { /* ignored */ }
  if (!initGuard.isCurrent(token)) return
  await Promise.all([
    loadEnable(),
    store.fetchAll(),
    loadSettings(),
    loadGames(),
    loadActiveExams(),
    loadTempAllow(),
    loadScanBypass(),
  ])
}

onMounted(async () => {
  await refreshAll()
  hasMounted = true
})

onActivated(() => {
  if (!hasMounted) return
  refreshAll()
})
</script>

<style scoped lang="scss">
.ng-control {
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.master-stats {
  border: 1px solid var(--line-soft);
}

.master-action-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 14px;
}

.master-action-left,
.master-action-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.override-pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid color-mix(in srgb, var(--warn) 42%, transparent);
  background: var(--warn-soft);
  color: var(--ink-900);
  font-size: 12.5px;
  font-weight: 600;
  height: 32px;
  padding: 0 12px;
  border-radius: 999px;
  cursor: pointer;

  &:hover {
    border-color: var(--warn);
    color: var(--warn);
  }

  .ov-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--warn);
  }
}

.role-hint {
  margin-top: 12px;
  padding: 9px 12px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  font-size: 12.5px;
  color: var(--ink-500);
}

.rules-bridge-bar {
  margin-top: 14px;
  padding: 11px 14px;
  border-radius: 10px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.rules-bridge-stats {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--ink-600);

  strong {
    color: var(--ink-900);
    font-variant-numeric: tabular-nums;
  }
}

.bridge-label {
  font-weight: 600;
  color: var(--ink-900);
  margin-right: 4px;
}

.bridge-sep {
  color: var(--ink-300);
}

.block-form {
  :deep(.el-form-item) {
    margin-bottom: 16px;
  }
}

.inline-field {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  flex-wrap: wrap;
  width: 100%;
}

.field-hint {
  color: var(--ink-400);
  font-size: 12.5px;
  line-height: 1.55;
  flex: 1;
  min-width: 220px;

  &.is-danger {
    color: var(--bad);
  }

  code {
    font-family: Consolas, Menlo, monospace;
    background: var(--surface-2);
    border: 1px solid var(--line-soft);
    padding: 0 5px;
    border-radius: 4px;
    color: var(--ink-900);
  }
}

.info-callout {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 16px;
  font-size: 12.5px;
  color: var(--ink-600);
  line-height: 1.6;

  code {
    font-family: Consolas, Menlo, monospace;
    background: var(--surface);
    border: 1px solid var(--line-soft);
    padding: 0 5px;
    border-radius: 4px;
    color: var(--ink-900);
  }
}

.warn-callout {
  background: var(--warn-soft);
  border: 1px solid color-mix(in srgb, var(--warn) 36%, transparent);
  border-radius: 10px;
  padding: 10px 14px;
  margin: 0 0 16px;
  font-size: 12.5px;
  color: var(--ink-900);
  line-height: 1.6;
}

.scan-all-control {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.bypass-collapse {
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 0 12px;
  background: var(--surface-2);

  :deep(.el-collapse-item__header) {
    font-size: 13px;
    height: 36px;
    line-height: 36px;
    border: none;
    background: transparent;
  }

  :deep(.el-collapse-item__wrap) {
    border: none;
    background: transparent;
  }

  :deep(.el-collapse-item__content) {
    padding-bottom: 10px;
  }
}

.bypass-title {
  color: var(--ink-700);
  font-weight: 600;
}

.bypass-sub {
  color: var(--ink-400);
  font-weight: 400;
}

.bypass-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 4px 0 8px;
}

.bypass-foot {
  display: block;
}

.form-btn-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.custom-html-editor {
  display: flex;
  gap: 14px;
  width: 100%;
  flex-wrap: wrap;
}

.che-pane {
  flex: 1 1 300px;
  min-width: 260px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.che-input :deep(textarea) {
  font-family: Consolas, Menlo, monospace;
  font-size: 12.5px;
  line-height: 1.5;
}

.che-preview-label {
  color: var(--ink-400);
  font-size: 12.5px;
}

.che-preview {
  width: 100%;
  height: 278px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #ffffff; /* intentional light: webpage preview canvas */
}

.temp-form-grid {
  display: grid;
  grid-template-columns: minmax(180px, 1.1fr) auto minmax(150px, 1fr) minmax(190px, 1.2fr) minmax(200px, 1.3fr) auto;
  gap: 10px;
  align-items: center;
}

.temp-duration {
  display: inline-flex;
  align-items: center;
  gap: 6px;

  .unit-text {
    font-size: 12.5px;
    color: var(--ink-500);
    white-space: nowrap;
  }
}

.temp-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.temp-scope-tip {
  margin-top: 8px;
  font-size: 12px;
  color: var(--ink-400);

  strong {
    color: var(--ink-700);
  }
}

.scene-table {
  margin-top: 14px;
}

.mono-code {
  font-family: Consolas, Menlo, monospace;
  font-size: 12.5px;
  color: var(--ink-900);
}

@media (max-width: 1280px) {
  .temp-form-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 900px) {
  .ng-control {
    gap: 12px;
  }

  .block-form :deep(.el-radio-group) {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 4px;
  }

  .block-form :deep(.el-input),
  .block-form :deep(.el-textarea) {
    max-width: 100% !important;
  }

  .che-pane {
    flex: 1 1 100%;
    min-width: 0;
  }

  .che-preview {
    height: 220px;
  }

  .temp-form-grid {
    grid-template-columns: 1fr;
  }
}

.mobile-card-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
</style>
