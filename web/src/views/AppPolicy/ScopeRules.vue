<template>
  <div class="scope-layout">
    <!-- 左：作用域导航栏 -->
    <ControlScopeSidebar
      :selected-layer="store.scope.layer"
      :selected-target-id="store.scope.targetId"
      :groups="sidebarGroups"
      :devices="sidebarDevices"
      :show-global="true"
      :global-badge="globalBadge"
      :badges="scopeBadges"
      :override-count="visibleOverrides.length"
      @select="onSelectScope"
      @manage-overrides="openOverridesDialog"
    />

    <!-- 右：开关控制条 + 规则/关键词一体化卡片 -->
    <div class="scope-main">
      <ControlOverrideBar
        :layer="store.scope.layer"
        :scope-label="currentScopeLabel"
        :parent-label="parentLabel"
        :inheritance-path="inheritancePath"
        :summary-line="summaryLine"
        :switches="overrideSwitches"
        :override-count="visibleOverrides.length"
        :can-edit="canEditScope"
        :can-preview="true"
        :show-sync="true"
        :syncing="syncing"
        :is-bigscreen="isCurrentBigscreen"
        rule-explain="开关按「单台设备 > 所属分组 > 全部设备」就近生效；规则逐层叠加，白名单始终优先于黑名单与关键词。修改后立即保存并通知在线设备自动同步。"
        @change-switch="onSwitchChange"
        @manage-overrides="openOverridesDialog"
        @preview="openPreview"
        @sync="onSyncScope"
      />

      <!-- 规则管理卡片（应用规则 + 名称/标题关键词） -->
      <UiCard>
        <template #header>
          <div class="rules-card-hd">
            <div class="rules-card-hd-left">
              <UiSegmented
                v-model="activeSubTab"
                size="sm"
                :options="subTabOptions"
              />
              <UiBadge v-if="!canEditScope" tone="muted">只读（仅管理员可改全局默认）</UiBadge>
            </div>
            <div class="rules-card-hd-right">
              <RuleGlobalSearch :fetch-all="fetchAllRules" @locate="locateRule" />
              <UiButton
                v-if="activeSubTab === 'apps'"
                variant="primary"
                size="sm"
                :disabled="!canEditScope || isCurrentBigscreen"
                @click="openAdd"
              >
                添加规则
              </UiButton>
            </div>
          </div>
        </template>

        <!-- Sub-tab 1: 应用规则 -->
        <template v-if="activeSubTab === 'apps'">
          <UiToolbar>
            <template #filters>
              <el-input
                v-model="filterText"
                placeholder="过滤规则值 / 备注 / 创建者"
                clearable
                size="small"
                :style="{ width: isMobile ? '100%' : '240px' }"
              />
              <el-select
                v-model="policyFilter"
                size="small"
                placeholder="全部类型"
                clearable
                :style="{ width: isMobile ? '100%' : '170px' }"
              >
                <el-option label="黑名单（禁止运行）" value="blacklist" />
                <el-option label="白名单（允许/免拦截）" value="whitelist" />
              </el-select>
              <span v-if="filterText || policyFilter" class="filter-count">
                显示 {{ filteredRules.length }} / {{ store.rules.length }} 条
              </span>
            </template>
          </UiToolbar>

          <el-table
            v-if="!isMobile"
            ref="tableRef"
            :data="filteredRules"
            :row-class-name="rowClassName"
            v-loading="store.loading"
            stripe
            @row-contextmenu="onRowContextMenu"
          >
            <el-table-column label="匹配方式" width="106">
              <template #default="{ row }">
                <UiBadge :tone="matchBadgeTone(row.match_type)">{{ matchLabel(row.match_type) }}</UiBadge>
              </template>
            </el-table-column>
            <el-table-column prop="match_value" label="匹配值" min-width="190" show-overflow-tooltip>
              <template #default="{ row }">
                <code class="mono-val">{{ row.match_value }}</code>
              </template>
            </el-table-column>
            <el-table-column label="规则类型" width="164">
              <template #default="{ row }">
                <UiBadge :tone="row.policy_type === 'blacklist' ? 'bad' : 'ok'">
                  {{ policyTypeFullLabel(row.policy_type) }}
                </UiBadge>
              </template>
            </el-table-column>
            <el-table-column label="自启动" width="90" align="center">
              <template #default="{ row }">
                <el-tooltip
                  v-if="row.policy_type === 'whitelist' && row.auto_start"
                  :content="row.start_command ? `启动命令：${row.start_command}` : '未填写启动命令（按默认路径尝试启动）'"
                  placement="top"
                >
                  <UiBadge tone="brand">已开启</UiBadge>
                </el-tooltip>
                <span v-else class="muted-cell">—</span>
              </template>
            </el-table-column>
            <el-table-column label="启用" width="76" align="center">
              <template #default="{ row }">
                <el-switch
                  :model-value="!!row.enabled"
                  size="small"
                  :disabled="!canEditScope || isCurrentBigscreen"
                  :loading="rowBusy.isBusy(row.id)"
                  @change="(v: string | number | boolean) => toggleRule(row, Boolean(v))"
                />
              </template>
            </el-table-column>
            <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip>
              <template #default="{ row }">
                <span v-if="row.note">{{ row.note }}</span>
                <span v-else class="muted-cell">—</span>
              </template>
            </el-table-column>
            <el-table-column v-if="auth.isAdmin" prop="created_by" label="创建者" width="100" show-overflow-tooltip />
            <el-table-column label="操作" width="114" align="right">
              <template #default="{ row }">
                <UiButton
                  variant="text"
                  size="sm"
                  :disabled="!canEditScope || isCurrentBigscreen"
                  @click="openEdit(row)"
                >
                  编辑
                </UiButton>
                <UiButton
                  variant="text"
                  size="sm"
                  class="danger-text-btn"
                  :disabled="!canEditScope || isCurrentBigscreen"
                  :loading="rowBusy.isBusy(row.id)"
                  @click="removeRule(row)"
                >
                  删除
                </UiButton>
              </template>
            </el-table-column>
            <template #empty>
              <UiEmpty :description="filterText || policyFilter ? '没有匹配的应用规则' : '当前作用域暂无应用规则'" />
            </template>
          </el-table>

          <div v-else v-loading="store.loading" class="mobile-rule-list">
            <MobileListCard
              v-for="row in filteredRules"
              :key="row.id"
              :class="rowClassName({ row })"
            >
              <template #title>
                <code class="mono-val">{{ row.match_value }}</code>
              </template>
              <template #status>
                <UiBadge :tone="row.policy_type === 'blacklist' ? 'bad' : 'ok'">
                  {{ policyTypeFullLabel(row.policy_type) }}
                </UiBadge>
              </template>
              <template #meta>
                <UiBadge :tone="matchBadgeTone(row.match_type)">{{ matchLabel(row.match_type) }}</UiBadge>
                <UiBadge v-if="row.policy_type === 'whitelist' && row.auto_start" tone="brand">自启动</UiBadge>
                <span v-if="auth.isAdmin && row.created_by">创建者：{{ row.created_by }}</span>
                <span v-if="row.note">备注：{{ row.note }}</span>
              </template>
              <template #extra>
                <div class="mobile-rule-footer">
                  <div class="mobile-rule-switch">
                    <span class="mobile-rule-switch-label">启用</span>
                    <el-switch
                      :model-value="!!row.enabled"
                      size="small"
                      :disabled="!canEditScope || isCurrentBigscreen"
                      :loading="rowBusy.isBusy(row.id)"
                      @change="(v: string | number | boolean) => toggleRule(row, Boolean(v))"
                    />
                  </div>
                  <div class="mobile-rule-ops">
                    <UiButton
                      variant="text"
                      size="sm"
                      :disabled="!canEditScope || isCurrentBigscreen"
                      @click="openEdit(row)"
                    >
                      编辑
                    </UiButton>
                    <UiButton
                      variant="text"
                      size="sm"
                      class="danger-text-btn"
                      :disabled="!canEditScope || isCurrentBigscreen"
                      :loading="rowBusy.isBusy(row.id)"
                      @click="removeRule(row)"
                    >
                      删除
                    </UiButton>
                  </div>
                </div>
              </template>
            </MobileListCard>
            <UiEmpty
              v-if="filteredRules.length === 0 && !store.loading"
              :description="filterText || policyFilter ? '没有匹配的应用规则' : '当前作用域暂无应用规则'"
            />
          </div>
        </template>

        <!-- Sub-tab 2: 名称/标题关键词（三层） -->
        <template v-else>
          <div class="kw-hint-box">
            匹配进程名或窗口标题包含该关键词的程序（受黑名单拦截开关控制，白名单软件不受影响）
          </div>

          <div class="kw-add-bar">
            <el-input
              v-model="newKeyword"
              placeholder="输入要拦截的进程名或窗口标题关键词（如：游戏、传奇、Steam）"
              size="small"
              clearable
              :disabled="!canEditScope || isCurrentBigscreen"
              style="max-width: 380px"
              @keyup.enter="addKeyword"
            />
            <UiButton
              variant="primary"
              size="sm"
              :disabled="!canEditScope || isCurrentBigscreen || !newKeyword.trim()"
              :loading="addingKw"
              @click="addKeyword"
            >
              添加关键词
            </UiButton>
          </div>

          <div v-loading="keywordsLoading" class="kw-list-wrap">
            <div v-if="keywords.length > 0" class="kw-chip-grid">
              <div v-for="kw in keywords" :key="kw.id ?? kw.keyword" class="kw-chip">
                <span class="kw-chip-text">{{ kw.keyword }}</span>
                <button
                  v-if="canEditScope && !isCurrentBigscreen"
                  type="button"
                  class="kw-chip-del"
                  :disabled="kwBusy.isBusy(kw.id ?? -1)"
                  title="删除关键词"
                  @click="removeKeyword(kw)"
                >
                  ×
                </button>
              </div>
            </div>
            <UiEmpty v-else-if="!keywordsLoading" description="当前作用域暂无名称/标题关键词" />
          </div>
        </template>
      </UiCard>
    </div>

    <!-- 右键菜单（强制使用 ContextMenu.vue） -->
    <ContextMenu v-model="ctx.visible" :x="ctx.x" :y="ctx.y" :items="ctxItems" />

    <!-- 单独开关覆盖管理弹窗 -->
    <ControlOverridesDialog
      v-model="overridesDialogVisible"
      :rows="overrideDialogRows"
      :busy="resettingOverrides"
      @reset-targets="onResetTargets"
      @reset-all="onResetAll"
    />

    <!-- 添加/编辑应用规则弹窗 -->
    <el-dialog
      v-model="dialog.visible"
      :title="dialog.editId ? '编辑应用规则' : '添加应用规则'"
      :width="isMobile ? '94%' : '520px'"
      destroy-on-close
    >
      <el-form
        :model="form"
        :label-position="isMobile ? 'top' : 'right'"
        :label-width="isMobile ? 'auto' : '96px'"
      >
        <el-form-item label="匹配方式">
          <el-select v-model="form.match_type" style="width: 100%">
            <el-option label="进程名（文件名）" value="name" />
            <el-option label="完整路径" value="path" />
            <el-option label="发布者（数字签名，改名无效）" value="publisher" />
            <el-option label="SHA256 文件哈希" value="sha256" />
            <el-option label="窗口标题" value="title" />
          </el-select>
        </el-form-item>
        <el-form-item label="匹配值">
          <el-input v-model="form.match_value" :placeholder="matchPlaceholder" />
        </el-form-item>
        <el-form-item label="规则类型">
          <el-radio-group v-model="form.policy_type">
            <el-radio-button value="blacklist">黑名单（禁止运行）</el-radio-button>
            <el-radio-button value="whitelist">白名单（允许/免拦截）</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <template v-if="form.policy_type === 'whitelist'">
          <el-form-item label="自启动">
            <div class="inline-field">
              <el-switch v-model="form.auto_start" />
              <span class="field-hint">开启后客户端守护检测到程序未运行时将尝试自动启动</span>
            </div>
          </el-form-item>
          <el-form-item v-if="form.auto_start" label="启动命令">
            <el-input v-model="form.start_command" placeholder="完整可执行文件路径或启动命令行" />
          </el-form-item>
        </template>
        <el-form-item label="备注">
          <el-input v-model="form.note" maxlength="80" placeholder="可选说明" />
        </el-form-item>
      </el-form>
      <template #footer>
        <UiButton @click="dialog.visible = false">取消</UiButton>
        <UiButton variant="primary" :loading="submitting" @click="submitRule">保存</UiButton>
      </template>
    </el-dialog>

    <!-- 设备最终生效规则预览弹窗 -->
    <el-dialog
      v-model="preview.visible"
      title="设备最终生效规则预览"
      :width="isMobile ? '95%' : '800px'"
      destroy-on-close
    >
      <div class="preview-toolbar">
        <span class="preview-label">选择设备</span>
        <el-select
          v-model="preview.deviceId"
          filterable
          placeholder="选择要查看的设备"
          style="flex: 1; max-width: 360px"
          @change="runPreview"
        >
          <DeviceOptions :devices="devices">
            <template #default="{ device }">
              <el-option :label="deviceDisplayName(device)" :value="device.id" />
            </template>
          </DeviceOptions>
        </el-select>
        <UiButton size="sm" :loading="store.effectiveLoading" :disabled="!preview.deviceId" @click="runPreview">
          刷新预览
        </UiButton>
      </div>

      <div v-loading="store.effectiveLoading" class="preview-body">
        <template v-if="store.effective">
          <div v-if="store.effective.is_bigscreen" class="preview-notice">
            该设备已标记为教室大屏，自动豁免全部设备与分组级别的通用管控规则。
          </div>

          <!-- 生效开关汇总 -->
          <div class="preview-summary-grid">
            <div class="preview-stat">
              <span class="preview-stat-label">黑名单拦截</span>
              <div class="preview-stat-val">
                <UiBadge :tone="store.effective.blacklist_enabled ? 'ok' : 'muted'">
                  {{ store.effective.blacklist_enabled ? '已开启' : '已停用' }}
                </UiBadge>
                <span v-if="store.effective.blacklist_source" class="preview-src">
                  来源：{{ effectiveSourceLabel(store.effective.blacklist_source) }}
                </span>
              </div>
            </div>
            <div class="preview-stat">
              <span class="preview-stat-label">白名单严格模式</span>
              <div class="preview-stat-val">
                <UiBadge :tone="store.effective.whitelist_enabled ? 'warn' : 'muted'">
                  {{ store.effective.whitelist_enabled ? '已开启' : '已停用' }}
                </UiBadge>
                <span v-if="store.effective.whitelist_source" class="preview-src">
                  来源：{{ effectiveSourceLabel(store.effective.whitelist_source) }}
                </span>
              </div>
            </div>
            <div class="preview-stat">
              <span class="preview-stat-label">策略版本</span>
              <div class="preview-stat-val">
                <code class="mono-val">{{ store.effective.policy_version || '—' }}</code>
              </div>
            </div>
          </div>

          <!-- 生效应用规则 -->
          <div class="preview-section">
            <div class="preview-sec-hd">
              <span>生效应用规则</span>
              <span class="preview-sec-count">{{ (store.effective.items || []).length }} 条</span>
            </div>
            <el-table :data="store.effective.items || []" size="small" stripe max-height="240">
              <el-table-column label="来源" width="94">
                <template #default="{ row }">
                  <UiBadge :tone="sourceTone(row.source)">{{ sourceLabel(row.source) }}</UiBadge>
                </template>
              </el-table-column>
              <el-table-column label="匹配方式" width="96">
                <template #default="{ row }">
                  <UiBadge :tone="matchBadgeTone(row.match_type)">{{ matchLabel(row.match_type) }}</UiBadge>
                </template>
              </el-table-column>
              <el-table-column label="匹配值" min-width="180" show-overflow-tooltip>
                <template #default="{ row }">
                  <code class="mono-val">{{ row.match_value || row.process_name }}</code>
                </template>
              </el-table-column>
              <el-table-column label="规则类型" width="152">
                <template #default="{ row }">
                  <UiBadge :tone="row.policy_type === 'blacklist' ? 'bad' : 'ok'">
                    {{ policyTypeFullLabel(row.policy_type) }}
                  </UiBadge>
                </template>
              </el-table-column>
              <el-table-column label="自启动" width="84" align="center">
                <template #default="{ row }">
                  <el-tooltip
                    v-if="row.policy_type === 'whitelist' && row.auto_start"
                    :content="row.start_command || '默认路径启动'"
                    placement="top"
                  >
                    <UiBadge tone="brand">自启动</UiBadge>
                  </el-tooltip>
                  <span v-else class="muted-cell">—</span>
                </template>
              </el-table-column>
              <template #empty>
                <div class="preview-empty-inline">当前无生效的应用规则</div>
              </template>
            </el-table>
          </div>

          <!-- 生效名称/标题关键词 -->
          <div class="preview-section">
            <div class="preview-sec-hd">
              <span>生效名称/标题关键词</span>
              <span class="preview-sec-count">{{ (store.effective.keywords || []).length }} 个</span>
            </div>
            <div v-if="(store.effective.keywords || []).length > 0" class="preview-kw-list">
              <div
                v-for="(kw, idx) in store.effective.keywords"
                :key="`${kw.source}-${kw.keyword}-${idx}`"
                class="preview-kw-item"
              >
                <span class="preview-kw-text">{{ kw.keyword }}</span>
                <UiBadge :tone="sourceTone(kw.source)">{{ sourceLabel(kw.source) }}</UiBadge>
              </div>
            </div>
            <div v-else class="preview-empty-inline">当前无生效的关键词规则</div>
          </div>

          <!-- 受保护进程 -->
          <div class="preview-section">
            <div class="preview-sec-hd">
              <span>受保护进程</span>
              <span class="preview-sec-count">{{ (store.effective.protection || []).length }} 个</span>
            </div>
            <el-table
              v-if="(store.effective.protection || []).length > 0"
              :data="store.effective.protection"
              size="small"
              stripe
              max-height="180"
            >
              <el-table-column prop="process_name" label="进程名" min-width="150" show-overflow-tooltip>
                <template #default="{ row }">
                  <code class="mono-val">{{ row.process_name }}</code>
                </template>
              </el-table-column>
              <el-table-column label="保护模式" width="180">
                <template #default="{ row }">
                  <UiBadge tone="brand">{{ protectModeLabel(row.mode) }}</UiBadge>
                </template>
              </el-table-column>
              <el-table-column label="自动重启" width="90" align="center">
                <template #default="{ row }">
                  <span>{{ row.auto_restart ? '是' : '否' }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="start_command" label="启动路径" min-width="160" show-overflow-tooltip>
                <template #default="{ row }">
                  <span v-if="row.start_command">{{ row.start_command }}</span>
                  <span v-else class="muted-cell">—</span>
                </template>
              </el-table-column>
            </el-table>
            <div v-else class="preview-empty-inline">当前无受保护进程</div>
          </div>
        </template>
        <UiEmpty v-else-if="!store.effectiveLoading" description="请选择一台设备查看最终生效规则" />
      </div>

      <template #footer>
        <UiButton @click="preview.visible = false">关闭</UiButton>
      </template>
    </el-dialog>

    <!-- 查重弹窗 -->
    <DuplicateRuleDialog
      v-model="dup.visible"
      :detail="dup.detail"
      :kind-label="kindLabel"
      :scope-label="scopeLabelOf"
      @locate="locateRule"
      @force="onDupForce"
      @enable="onDupEnable"
    />
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'AppPolicyScopeRules' })
import { ref, reactive, computed, watch, onMounted, onActivated } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import ControlScopeSidebar, {
  type ControlLayer,
  type ScopeBadge,
  type ScopeDeviceItem,
  type ScopeGroupItem,
} from '@/components/control/ControlScopeSidebar.vue'
import ControlOverrideBar, { type ControlSwitchItem } from '@/components/control/ControlOverrideBar.vue'
import ControlOverridesDialog, { type OverrideRow } from '@/components/control/ControlOverridesDialog.vue'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import DuplicateRuleDialog from '@/components/common/DuplicateRuleDialog.vue'
import RuleGlobalSearch, { type RuleSearchEntry } from '@/components/common/RuleGlobalSearch.vue'
import { UiBadge, UiButton, UiCard, UiEmpty, UiSegmented, UiToolbar } from '@/components/ui'
import { useAppPolicyStore } from '@/stores/appPolicy'
import { useAuthStore } from '@/stores/auth'
import { useBusyIds } from '@/composables/useBusyIds'
import { useRowFlash } from '@/composables/useRowFlash'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import { extractDupDetail, type DuplicateDetail, type DuplicateEntry } from '@/utils/ruleDedup'
import { getGroups, type GroupItem } from '@/api/groups'
import { getDevices, deviceDisplayName, type Device } from '@/api/devices'
import {
  listAppPolicies,
  pushClassroomAppPolicy,
  getAppPolicyKeywords,
  addAppPolicyKeyword,
  deleteAppPolicyKeyword,
  type AppPolicyLayer,
  type AppPolicyMatchType,
  type AppPolicyRule,
  type AppPolicyEnableOverrideRow,
  type KeywordItem,
} from '@/api/classroom'

const route = useRoute()
const store = useAppPolicyStore()
const auth = useAuthStore()
const isMobile = useIsMobile(900)

const groups = ref<GroupItem[]>([])
const devices = ref<Device[]>([])
const enableSaving = ref(false)
const syncing = ref(false)
const rowBusy = useBusyIds()

// ===== 子标签：应用规则 / 名称标题关键词 =====
const activeSubTab = ref<'apps' | 'keywords'>('apps')
const subTabOptions = computed(() => [
  { value: 'apps', label: `应用规则 (${store.rules.length})` },
  { value: 'keywords', label: `名称/标题关键词 (${keywords.value.length})` },
])

// ===== 侧边栏数据映射 =====
const sidebarGroups = computed<ScopeGroupItem[]>(() =>
  groups.value.map((g) => ({ id: g.id, name: g.name })),
)

const sidebarDevices = computed<ScopeDeviceItem[]>(() =>
  devices.value.map((d) => ({
    id: d.id,
    device_name: deviceDisplayName(d),
    name: d.name,
    ip_address: d.ip || '',
    status: d.online ? 'online' : 'offline',
    group_id: d.group_id ?? null,
    group_name: d.group_name,
    is_bigscreen: d.is_bigscreen,
  })),
)

const groupById = computed(() => {
  const m = new Map<string, GroupItem>()
  for (const g of groups.value) m.set(String(g.id), g)
  return m
})

const deviceById = computed(() => {
  const m = new Map<string, Device>()
  for (const d of devices.value) m.set(d.id, d)
  return m
})

// ===== 权限与当前作用域元数据 =====
const canEditScope = computed(() => auth.isAdmin || store.scope.layer !== 'global')

const currentDevice = computed<Device | null>(() => {
  if (store.scope.layer !== 'device') return null
  return deviceById.value.get(store.scope.targetId) || null
})

const isCurrentBigscreen = computed(() => Boolean(currentDevice.value?.is_bigscreen))

const currentScopeLabel = computed(() => {
  if (store.scope.layer === 'global') return '全部设备（默认）'
  if (store.scope.layer === 'group') {
    return groupById.value.get(store.scope.targetId)?.name || store.scope.label || `分组 ${store.scope.targetId}`
  }
  const d = currentDevice.value
  return d ? deviceDisplayName(d) : store.scope.label || store.scope.targetId
})

const parentLabel = computed(() => {
  if (store.scope.layer === 'group') return '全部设备'
  if (store.scope.layer === 'device') {
    const d = currentDevice.value
    if (d && d.group_id != null && groupById.value.has(String(d.group_id))) return '所属分组'
    return '全部设备'
  }
  return '上级'
})

const inheritancePath = computed(() => {
  if (store.scope.layer === 'global') return ''
  if (store.scope.layer === 'group') return '继承自：全部设备'
  const d = currentDevice.value
  if (d && d.group_id != null) {
    const gname = d.group_name || groupById.value.get(String(d.group_id))?.name
    if (gname) return `继承自：全部设备 › ${gname}`
  }
  return '继承自：全部设备'
})

const summaryLine = computed(() => {
  if (store.scope.layer === 'global') {
    const regular = devices.value.filter((d) => !d.is_bigscreen)
    const online = regular.filter((d) => d.online).length
    if (!auth.isAdmin) {
      return `当前共 ${regular.length} 台学生设备（${online} 台在线）· 全局默认对教师只读`
    }
    return `当前共 ${regular.length} 台学生设备（${online} 台在线），未单独设置的分组与设备均遵循此处配置`
  }
  if (store.scope.layer === 'group') {
    const members = devices.value.filter((d) => !d.is_bigscreen && String(d.group_id) === store.scope.targetId)
    const online = members.filter((d) => d.online).length
    return `本分组共 ${members.length} 台设备（${online} 台在线），规则在全局默认基础上叠加生效`
  }
  const d = currentDevice.value
  if (!d) return ''
  const parts = [d.online ? '在线' : '离线']
  if (d.ip) parts.push(d.ip)
  if (d.group_name) parts.push(`分组：${d.group_name}`)
  return parts.join(' · ')
})

// ===== 开关状态与覆盖管理 =====
const visibleOverrides = computed<AppPolicyEnableOverrideRow[]>(() => {
  const raw = store.enableInfo.overrides || []
  const nonEmpty = raw.filter((o) => o.blacklist_enabled !== null || o.whitelist_enabled !== null)
  if (auth.isAdmin) return nonEmpty
  return nonEmpty.filter((o) => {
    if (o.layer === 'group') return groupById.value.has(o.target_id)
    if (o.layer === 'device') return deviceById.value.has(o.target_id)
    return false
  })
})

const globalBadge = computed<ScopeBadge>(() => {
  const g = store.enableInfo.global
  if (g.whitelist_enabled) return { text: '白名单严格', tone: 'warn' }
  if (g.blacklist_enabled) return { text: '黑名单开启', tone: 'ok' }
  return { text: '已停用', tone: 'muted' }
})

function badgeForOverride(row: AppPolicyEnableOverrideRow): ScopeBadge {
  const gWl = Boolean(store.enableInfo.global.whitelist_enabled)
  if (row.whitelist_enabled === true) {
    return { text: '白名单严格', tone: 'warn' }
  }
  if (row.blacklist_enabled === false && (row.whitelist_enabled === false || (row.whitelist_enabled === null && !gWl))) {
    return { text: '单独停用', tone: 'bad' }
  }
  if (row.blacklist_enabled === true && (row.whitelist_enabled === false || (row.whitelist_enabled === null && !gWl))) {
    return { text: '单独开启', tone: 'ok' }
  }
  return { text: '单独设置', tone: 'brand' }
}

const scopeBadges = computed<Record<string, ScopeBadge | undefined>>(() => {
  const map: Record<string, ScopeBadge | undefined> = {}
  for (const row of visibleOverrides.value) {
    map[`${row.layer}:${row.target_id}`] = badgeForOverride(row)
  }
  return map
})

function findOverride(layer: 'group' | 'device', targetId: string): AppPolicyEnableOverrideRow | undefined {
  return (store.enableInfo.overrides || []).find((o) => o.layer === layer && o.target_id === targetId)
}

const overrideSwitches = computed<ControlSwitchItem[]>(() => {
  const gBl = Boolean(store.enableInfo.global.blacklist_enabled)
  const gWl = Boolean(store.enableInfo.global.whitelist_enabled)
  const layer = store.scope.layer
  const tid = store.scope.targetId

  if (layer === 'global') {
    return [
      {
        key: 'blacklist_enabled',
        label: '黑名单拦截',
        hint: '拦截黑名单进程与违规关键词',
        effectiveValue: gBl,
        effectiveSource: 'global',
        overrideValue: null,
        disabled: enableSaving.value,
      },
      {
        key: 'whitelist_enabled',
        label: '白名单严格模式',
        hint: '仅允许白名单内的软件运行',
        effectiveValue: gWl,
        effectiveSource: 'global',
        overrideValue: null,
        disabled: enableSaving.value,
      },
    ]
  }

  if (layer === 'group') {
    const row = findOverride('group', tid)
    const blOv = row?.blacklist_enabled ?? null
    const wlOv = row?.whitelist_enabled ?? null
    return [
      {
        key: 'blacklist_enabled',
        label: '黑名单拦截',
        hint: '拦截黑名单进程与违规关键词',
        effectiveValue: blOv !== null ? blOv : gBl,
        effectiveSource: blOv !== null ? 'group' : 'global',
        overrideValue: blOv,
        disabled: enableSaving.value,
      },
      {
        key: 'whitelist_enabled',
        label: '白名单严格模式',
        hint: '仅允许白名单内的软件运行',
        effectiveValue: wlOv !== null ? wlOv : gWl,
        effectiveSource: wlOv !== null ? 'group' : 'global',
        overrideValue: wlOv,
        disabled: enableSaving.value,
      },
    ]
  }

  // device layer
  const devRow = findOverride('device', tid)
  const blOv = devRow?.blacklist_enabled ?? null
  const wlOv = devRow?.whitelist_enabled ?? null
  const eff = store.enableInfo.effective_by_device?.[tid]
  const dev = deviceById.value.get(tid)
  const grpRow = dev?.group_id != null ? findOverride('group', String(dev.group_id)) : undefined

  const fallbackBlEff = blOv !== null ? blOv : (grpRow?.blacklist_enabled ?? gBl)
  const fallbackBlSrc: 'global' | 'group' | 'device' =
    blOv !== null ? 'device' : grpRow?.blacklist_enabled != null ? 'group' : 'global'
  const fallbackWlEff = wlOv !== null ? wlOv : (grpRow?.whitelist_enabled ?? gWl)
  const fallbackWlSrc: 'global' | 'group' | 'device' =
    wlOv !== null ? 'device' : grpRow?.whitelist_enabled != null ? 'group' : 'global'

  return [
    {
      key: 'blacklist_enabled',
      label: '黑名单拦截',
      hint: '拦截黑名单进程与违规关键词',
      effectiveValue: eff ? Boolean(eff.blacklist_enabled) : fallbackBlEff,
      effectiveSource: eff ? eff.blacklist_source : fallbackBlSrc,
      overrideValue: blOv,
      disabled: enableSaving.value,
    },
    {
      key: 'whitelist_enabled',
      label: '白名单严格模式',
      hint: '仅允许白名单内的软件运行',
      effectiveValue: eff ? Boolean(eff.whitelist_enabled) : fallbackWlEff,
      effectiveSource: eff ? eff.whitelist_source : fallbackWlSrc,
      overrideValue: wlOv,
      disabled: enableSaving.value,
    },
  ]
})

async function onSwitchChange(payload: { key: string; value: boolean | null }) {
  if (!canEditScope.value || enableSaving.value) return
  enableSaving.value = true
  try {
    // 严格单字段更新，绝不覆盖另一个开关的状态
    if (payload.key === 'blacklist_enabled') {
      await store.setEnable({ blacklist_enabled: payload.value })
    } else if (payload.key === 'whitelist_enabled') {
      await store.setEnable({ whitelist_enabled: payload.value })
    } else {
      return
    }
    ElMessage.success('开关状态已保存，已通知在线设备自动同步')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '设置失败')
  } finally {
    enableSaving.value = false
  }
}

async function onSyncScope() {
  if (syncing.value) return
  let targetIds: string[] = []
  if (store.scope.layer === 'device' && store.scope.targetId) {
    targetIds = [store.scope.targetId]
  } else if (store.scope.layer === 'group' && store.scope.targetId) {
    targetIds = devices.value
      .filter((d) => !d.is_bigscreen && String(d.group_id) === store.scope.targetId)
      .map((d) => d.id)
  } else {
    targetIds = devices.value.filter((d) => !d.is_bigscreen).map((d) => d.id)
    if (!targetIds.length) targetIds = devices.value.map((d) => d.id)
  }
  if (!targetIds.length) {
    ElMessage.warning('当前作用域下暂无可同步的设备')
    return
  }
  syncing.value = true
  try {
    await pushClassroomAppPolicy(targetIds)
    ElMessage.success('已通知在线设备同步（离线设备上线后自动拉取）')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '通知同步失败')
  } finally {
    syncing.value = false
  }
}

// ===== 单独覆盖管理弹窗 =====
const overridesDialogVisible = ref(false)
const resettingOverrides = ref(false)

const overrideDialogRows = computed<OverrideRow[]>(() =>
  visibleOverrides.value.map((row) => {
    const parts: string[] = []
    if (row.blacklist_enabled !== null && row.blacklist_enabled !== undefined) {
      parts.push(`黑名单：${row.blacklist_enabled ? '开启' : '停用'}`)
    }
    if (row.whitelist_enabled !== null && row.whitelist_enabled !== undefined) {
      parts.push(`白名单：${row.whitelist_enabled ? '开启' : '停用'}`)
    }
    let name = row.target_id
    let sub = ''
    if (row.layer === 'group') {
      name = groupById.value.get(row.target_id)?.name || `分组 ${row.target_id}`
    } else {
      const dev = deviceById.value.get(row.target_id)
      if (dev) {
        name = deviceDisplayName(dev)
        sub = [dev.group_name, dev.ip].filter(Boolean).join(' · ')
      }
    }
    let tone: OverrideRow['tone'] = 'brand'
    if (row.whitelist_enabled === true) tone = 'warn'
    else if (row.blacklist_enabled === false) tone = 'bad'
    else if (row.blacklist_enabled === true) tone = 'ok'

    return {
      layer: row.layer,
      target_id: row.target_id,
      name,
      sub,
      stateText: parts.join(' · ') || '已单独设置',
      tone,
      updated_at: row.updated_at,
    }
  }),
)

function openOverridesDialog() {
  overridesDialogVisible.value = true
}

async function onResetTargets(targets: Array<{ layer: 'group' | 'device'; target_id: string }>) {
  if (!targets.length || resettingOverrides.value) return
  resettingOverrides.value = true
  try {
    const res = await store.resetOverrides({ targets })
    ElMessage.success(`已恢复 ${res.cleared ?? targets.length} 项为跟随上级继承，已通知在线设备同步`)
    if (visibleOverrides.value.length === 0) {
      overridesDialogVisible.value = false
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '恢复继承失败')
  } finally {
    resettingOverrides.value = false
  }
}

async function onResetAll(scope: 'all' | 'groups' | 'devices') {
  if (resettingOverrides.value) return
  resettingOverrides.value = true
  try {
    if (!auth.isAdmin) {
      const targets = visibleOverrides.value
        .filter((o) => scope === 'all' || (scope === 'groups' ? o.layer === 'group' : o.layer === 'device'))
        .map((o) => ({ layer: o.layer, target_id: o.target_id }))
      const res = await store.resetOverrides({ targets })
      ElMessage.success(`已恢复 ${res.cleared ?? targets.length} 项为跟随上级继承，已通知在线设备同步`)
    } else {
      const res = await store.resetOverrides({ scope })
      ElMessage.success(`已恢复 ${res.cleared ?? 0} 项为跟随上级继承，已通知在线设备同步`)
    }
    if (visibleOverrides.value.length === 0) {
      overridesDialogVisible.value = false
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '全部恢复继承失败')
  } finally {
    resettingOverrides.value = false
  }
}

// ===== 作用域切换 =====
function onSelectScope(payload: { layer: ControlLayer; targetId: string; label: string }) {
  store.setScope({ layer: payload.layer, targetId: payload.targetId, label: payload.label })
  filterText.value = ''
  policyFilter.value = ''
  store.loadRules()
  loadKeywords()
}

// ===== 名称/标题关键词（三层） =====
const keywords = ref<KeywordItem[]>([])
const keywordsLoading = ref(false)
const newKeyword = ref('')
const addingKw = ref(false)
const kwBusy = useBusyIds()
const kwGuard = createLatestRequest()

async function loadKeywords() {
  const token = kwGuard.next()
  keywordsLoading.value = true
  try {
    const res = await getAppPolicyKeywords({
      layer: store.scope.layer,
      target_id: store.scope.targetId,
    })
    if (!kwGuard.isCurrent(token)) return
    keywords.value = res.keywords || []
  } catch {
    if (!kwGuard.isCurrent(token)) return
    keywords.value = []
  } finally {
    if (kwGuard.isCurrent(token)) keywordsLoading.value = false
  }
}

async function addKeyword() {
  if (!canEditScope.value || isCurrentBigscreen.value || addingKw.value) return
  const text = newKeyword.value.trim()
  if (!text) return
  addingKw.value = true
  try {
    const res = await addAppPolicyKeyword(text, {
      layer: store.scope.layer,
      target_id: store.scope.targetId,
    })
    if (res.ok) {
      newKeyword.value = ''
      ElMessage.success(`关键词「${text}」已保存并自动同步`)
      await loadKeywords()
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '添加失败（可能已存在）')
  } finally {
    addingKw.value = false
  }
}

async function removeKeyword(kw: KeywordItem) {
  if (!canEditScope.value || isCurrentBigscreen.value || !kw.id) return
  const id = kw.id
  await kwBusy.run(id, async () => {
    try {
      await deleteAppPolicyKeyword(id)
      keywords.value = keywords.value.filter((k) => k.id !== id)
      ElMessage.success('已删除关键词并自动同步')
    } catch {
      ElMessage.error('删除关键词失败')
    }
  })
}

// ===== 查重弹窗 + 定位 + 表内过滤 =====
const tableRef = ref()
const { rowClassName, flash } = useRowFlash(tableRef)
const dup = reactive({
  visible: false,
  detail: null as DuplicateDetail | null,
  retry: null as null | (() => Promise<void>),
})

function kindLabel(_kind: string) {
  return '应用规则'
}

function scopeName(layer: AppPolicyLayer, tid: string): string {
  if (layer === 'global') return '全部设备（默认）'
  if (layer === 'group') return groupById.value.get(tid)?.name || `分组 ${tid}`
  const d = deviceById.value.get(tid)
  return d ? deviceDisplayName(d) : tid
}

function scopeLabelOf(e: { layer: AppPolicyLayer; target_id: string }): string {
  if (e.layer === 'global') return '全部设备'
  if (e.layer === 'group') return '分组 · ' + scopeName('group', e.target_id)
  return '设备 · ' + scopeName('device', e.target_id)
}

async function locateRule(entry: { layer: AppPolicyLayer; target_id: string; id: number }) {
  dup.visible = false
  activeSubTab.value = 'apps'
  store.setScope({ layer: entry.layer, targetId: entry.target_id, label: scopeName(entry.layer, entry.target_id) })
  filterText.value = ''
  policyFilter.value = ''
  await Promise.all([store.loadRules(), loadKeywords()])
  if (!store.rules.some((r) => r.id === entry.id)) {
    ElMessage.info('规则存在但当前列表不可见（可能由其他教师创建）')
    return
  }
  await flash(entry.id)
}

function onDupCaught(e: any, retry: () => Promise<void>): boolean {
  const det = extractDupDetail(e)
  if (!det) return false
  dup.detail = det
  dup.retry = retry
  dup.visible = true
  return true
}

async function onDupForce() {
  dup.visible = false
  const retry = dup.retry
  if (!retry) return
  try {
    await retry()
  } catch (e: any) {
    if (!onDupCaught(e, retry)) {
      ElMessage.error(e?.response?.data?.detail || e?.message || '保存失败')
    }
  }
}

async function onDupEnable(e: DuplicateEntry) {
  dup.visible = false
  try {
    await store.editRule(e.id, { enabled: true })
    ElMessage.success('已启用已有规则并自动同步')
    await locateRule(e as any)
  } catch {
    ElMessage.error('操作失败')
  }
}

const filterText = ref('')
const policyFilter = ref<'' | 'blacklist' | 'whitelist'>('')

const filteredRules = computed(() => {
  const s = filterText.value.trim().toLowerCase()
  const pt = policyFilter.value
  return store.rules.filter((r) => {
    if (pt && r.policy_type !== pt) return false
    if (!s) return true
    return (
      r.match_value.toLowerCase().includes(s) ||
      (r.note || '').toLowerCase().includes(s) ||
      (r.created_by || '').toLowerCase().includes(s)
    )
  })
})

async function fetchAllRules(): Promise<RuleSearchEntry[]> {
  const res = await listAppPolicies()
  return (res.rules || []).map((r) => ({
    id: r.id,
    kind: 'rule',
    kindLabel: r.policy_type === 'blacklist' ? '黑名单' : '白名单',
    layer: r.layer,
    target_id: r.target_id,
    text: r.match_value,
    enabled: r.enabled,
    note: r.note,
    scopeLabel: scopeLabelOf(r),
  }))
}

// ===== 文本与徽章工具 =====
const matchPlaceholder = computed(
  () =>
    ({
      name: '例如 qq.exe',
      path: '例如 C:\\Games\\wow.exe',
      publisher: '例如 Valve（数字签名发布者子串）',
      sha256: '文件 SHA256（64 位十六进制）',
      title: '窗口标题关键词',
    } as Record<string, string>)[form.match_type] || '',
)

function policyTypeFullLabel(pt: string) {
  return pt === 'blacklist' ? '黑名单（禁止运行）' : '白名单（允许/免拦截）'
}

function matchLabel(t: string) {
  return (
    ({
      name: '进程名',
      path: '完整路径',
      publisher: '发布者',
      sha256: 'SHA256',
      title: '窗口标题',
    } as Record<string, string>)[t] || t
  )
}

function matchBadgeTone(t: string): 'brand' | 'muted' | 'warn' | 'ok' {
  return (
    ({
      name: 'brand',
      path: 'muted',
      publisher: 'warn',
      sha256: 'warn',
      title: 'ok',
    } as Record<string, 'brand' | 'muted' | 'warn' | 'ok'>)[t] || 'muted'
  )
}

function sourceLabel(s: string) {
  return ({ global: '全部设备', group: '所属分组', device: '本机' } as Record<string, string>)[s] || s
}

function effectiveSourceLabel(s: string) {
  return (
    ({
      global: '全部设备',
      group: '所属分组',
      device: '本机单独设置',
      bigscreen: '大屏豁免',
    } as Record<string, string>)[s] || s
  )
}

function sourceTone(s: string): 'muted' | 'ok' | 'warn' {
  return ({ global: 'muted', group: 'ok', device: 'warn' } as Record<string, 'muted' | 'ok' | 'warn'>)[s] || 'muted'
}

function protectModeLabel(mode?: string) {
  return (
    ({
      close: '阻止关闭',
      close_max_top: '阻止关闭 + 最大化 + 置顶',
      keep_minimized: '保持最小化',
    } as Record<string, string>)[mode || 'close'] || mode || '阻止关闭'
  )
}

// ===== 规则增删改 =====
const dialog = reactive({ visible: false, editId: 0 })
const submitting = ref(false)
const form = reactive({
  match_type: 'name' as AppPolicyMatchType,
  match_value: '',
  policy_type: 'blacklist' as 'blacklist' | 'whitelist',
  auto_start: false,
  start_command: '',
  note: '',
})

function openAdd() {
  if (!canEditScope.value || isCurrentBigscreen.value) return
  dialog.editId = 0
  Object.assign(form, {
    match_type: 'name',
    match_value: '',
    policy_type: 'blacklist',
    auto_start: false,
    start_command: '',
    note: '',
  })
  dialog.visible = true
}

function openEdit(row: AppPolicyRule) {
  if (!canEditScope.value || isCurrentBigscreen.value) return
  dialog.editId = row.id
  Object.assign(form, {
    match_type: row.match_type,
    match_value: row.match_value,
    policy_type: row.policy_type,
    auto_start: !!row.auto_start,
    start_command: row.start_command || '',
    note: row.note || '',
  })
  dialog.visible = true
}

async function doSubmit(force: boolean) {
  const cleanValue = form.match_value.trim()
  const isWl = form.policy_type === 'whitelist'
  if (dialog.editId) {
    await store.editRule(dialog.editId, {
      match_type: form.match_type,
      match_value: cleanValue,
      policy_type: form.policy_type,
      auto_start: isWl ? form.auto_start : false,
      start_command: isWl && form.auto_start ? form.start_command.trim() : '',
      note: form.note.trim(),
      force,
    })
  } else {
    await store.addRule({
      match_type: form.match_type,
      match_value: cleanValue,
      policy_type: form.policy_type,
      layer: store.scope.layer,
      target_id: store.scope.targetId,
      auto_start: isWl ? form.auto_start : false,
      start_command: isWl && form.auto_start ? form.start_command.trim() : '',
      note: form.note.trim(),
      force,
    })
  }
  dialog.visible = false
  ElMessage.success('规则已保存并自动通知在线设备同步')
}

async function submitRule() {
  if (submitting.value) return
  if (!form.match_value.trim()) {
    ElMessage.warning('匹配值不能为空')
    return
  }
  submitting.value = true
  try {
    await doSubmit(false)
  } catch (e: any) {
    if (onDupCaught(e, async () => { await doSubmit(true) })) return
    ElMessage.error(e?.response?.data?.detail || e?.message || '保存失败')
  } finally {
    submitting.value = false
  }
}

async function toggleRule(row: AppPolicyRule, v: boolean) {
  if (!canEditScope.value || isCurrentBigscreen.value) return
  await rowBusy.run(row.id, async () => {
    try {
      await store.editRule(row.id, { enabled: v })
      ElMessage.success(v ? '规则已启用并自动同步' : '规则已禁用并自动同步')
    } catch {
      ElMessage.error('操作失败')
      store.loadRules()
    }
  })
}

async function removeRule(row: AppPolicyRule) {
  if (!canEditScope.value || isCurrentBigscreen.value) return
  try {
    await ElMessageBox.confirm(`确认删除规则「${row.match_value}」吗？`, '删除规则', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  await rowBusy.run(row.id, async () => {
    try {
      await store.removeRule(row.id)
      ElMessage.success('规则已删除并自动通知在线设备同步')
    } catch {
      ElMessage.error('删除失败')
    }
  })
}

// ===== 右键菜单 =====
const ctx = reactive({ visible: false, x: 0, y: 0, row: null as AppPolicyRule | null })
const ctxItems = computed<ContextMenuItem[]>(() => {
  const locked = !canEditScope.value || isCurrentBigscreen.value
  return [
    { label: '编辑规则', disabled: locked, action: () => { if (ctx.row) openEdit(ctx.row) } },
    { label: ctx.row?.enabled ? '禁用规则' : '启用规则', disabled: locked, action: () => { if (ctx.row) toggleRule(ctx.row, !ctx.row.enabled) } },
    { separator: true },
    { label: '删除规则', danger: true, disabled: locked, action: () => { if (ctx.row) removeRule(ctx.row) } },
  ]
})

function onRowContextMenu(row: AppPolicyRule, _col: any, e: MouseEvent) {
  e.preventDefault()
  ctx.x = e.clientX
  ctx.y = e.clientY
  ctx.row = row
  ctx.visible = true
}

// ===== 设备最终生效规则预览 =====
const preview = reactive({ visible: false, deviceId: '' })

function openPreview() {
  if (store.scope.layer === 'device' && store.scope.targetId) {
    preview.deviceId = store.scope.targetId
  } else {
    const firstRegular = devices.value.find((d) => !d.is_bigscreen)
    preview.deviceId = firstRegular?.id || devices.value[0]?.id || ''
  }
  preview.visible = true
  if (preview.deviceId) {
    runPreview()
  }
}

async function runPreview() {
  if (preview.deviceId) {
    await store.loadEffective(preview.deviceId)
  }
}

// ===== 路由参数与生命周期 =====
function applyTabQuery() {
  if (route.query.tab === 'keywords') {
    activeSubTab.value = 'keywords'
  }
}

async function fetchMeta() {
  try {
    const [g, d] = await Promise.all([getGroups(), getDevices()])
    groups.value = g.groups || []
    devices.value = d.devices || []
  } catch {
    // ignore transient errors
  }
}

let skipFirstActivate = true

onMounted(async () => {
  applyTabQuery()
  await Promise.all([fetchMeta(), store.loadEnableOverrides()])
  // 非管理员教师默认选中第一个管理的分组，避免落在只读的全局层
  if (!auth.isAdmin && store.scope.layer === 'global') {
    if (groups.value.length > 0) {
      const g = groups.value[0]
      store.setScope({ layer: 'group', targetId: String(g.id), label: g.name })
    } else {
      const firstDev = devices.value.find((d) => !d.is_bigscreen)
      if (firstDev) {
        store.setScope({ layer: 'device', targetId: firstDev.id, label: deviceDisplayName(firstDev) })
      }
    }
  }
  await Promise.all([store.loadRules(), loadKeywords()])
})

onActivated(async () => {
  applyTabQuery()
  if (skipFirstActivate) {
    skipFirstActivate = false
    return
  }
  await Promise.all([fetchMeta(), store.loadEnableOverrides(), store.loadRules(), loadKeywords()])
})

watch(() => route.query.tab, applyTabQuery)
</script>

<style scoped lang="scss">
.scope-layout {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}

.scope-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.rules-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  width: 100%;
}

.rules-card-hd-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.rules-card-hd-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.filter-count {
  font-size: 12px;
  color: var(--ink-400);
}

.mono-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: var(--ink-900);
}

.muted-cell {
  color: var(--ink-400);
}

.danger-text-btn {
  color: var(--bad) !important;
}

.inline-field {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.field-hint {
  font-size: 12px;
  color: var(--ink-400);
}

/* 名称/标题关键词 */
.kw-hint-box {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 14px;
  font-size: 13px;
  color: var(--ink-600);
  margin-bottom: 14px;
}

.kw-add-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.kw-list-wrap {
  min-height: 80px;
}

.kw-chip-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.kw-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  background: var(--bad-soft);
  border: 1px solid color-mix(in srgb, var(--bad) 26%, transparent);
  color: var(--bad);
  font-size: 13px;
  font-weight: 500;
}

.kw-chip-del {
  border: none;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font-size: 15px;
  line-height: 1;
  padding: 0 2px;
  opacity: 0.72;

  &:hover:not(:disabled) {
    opacity: 1;
  }

  &:disabled {
    cursor: default;
    opacity: 0.4;
  }
}

/* 设备最终生效规则预览弹窗 */
.preview-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.preview-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-700);
}

.preview-body {
  min-height: 180px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.preview-notice {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--warn-soft);
  border: 1px solid color-mix(in srgb, var(--warn) 35%, transparent);
  color: var(--ink-900);
  font-size: 13px;
}

.preview-summary-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.preview-stat {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.preview-stat-label {
  font-size: 12px;
  color: var(--ink-400);
}

.preview-stat-val {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.preview-src {
  font-size: 12px;
  color: var(--ink-500);
}

.preview-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.preview-sec-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 700;
  color: var(--ink-900);
}

.preview-sec-count {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-400);
}

.preview-kw-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

.preview-kw-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px 4px 10px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
  font-size: 12.5px;
  color: var(--ink-900);
}

.preview-empty-inline {
  padding: 14px 12px;
  text-align: center;
  font-size: 12.5px;
  color: var(--ink-400);
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

@media (max-width: 960px) {
  .scope-layout {
    flex-direction: column;
  }

  .scope-main {
    width: 100%;
  }

  .preview-summary-grid {
    grid-template-columns: 1fr;
  }
}

.mobile-rule-list {
  min-height: 80px;
}

.mobile-rule-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--line-soft);
}

.mobile-rule-switch {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.mobile-rule-switch-label {
  font-size: 12px;
  color: var(--ink-500);
}

.mobile-rule-ops {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>
