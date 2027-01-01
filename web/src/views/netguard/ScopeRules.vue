<template>
  <div class="ng-scope-layout">
    <!-- 左栏：作用域导航 -->
    <ControlScopeSidebar
      :selected-layer="scope.layer"
      :selected-target-id="scope.targetId"
      :groups="groups"
      :devices="sidebarDevices"
      :show-global="true"
      :global-badge="globalSidebarBadge"
      :badges="sidebarBadges"
      :override-count="overrideRows.length"
      :allow-bigscreen-select="true"
      @select="onScopeSelect"
      @manage-overrides="overridesDialogOpen = true"
    />

    <!-- 右栏：启停开关条 + 规则管理卡片 -->
    <div class="ng-scope-main">
      <ControlOverrideBar
        :layer="scope.layer"
        :scope-label="scope.label"
        :parent-label="parentLabel"
        :inheritance-path="inheritancePath"
        :summary-line="summaryLine"
        :rule-explain="RULE_EXPLAIN"
        :switches="controlSwitches"
        :override-count="overrideRows.length"
        :can-edit="canEdit"
        :can-preview="true"
        :show-sync="true"
        :syncing="syncing"
        :is-bigscreen="isCurrentBigscreen"
        @change-switch="onSwitchChange"
        @manage-overrides="overridesDialogOpen = true"
        @preview="openPreviewDialog"
        @sync="onManualSync"
      />

      <div v-if="!canEdit" class="readonly-banner">
        当前为教师账号，全部设备默认规则仅供查看；请选择左侧您管理的分组或单台设备进行编辑。
      </div>

      <UiCard class="rules-card">
        <template #header>
          <div class="rules-card-head">
            <div class="rules-card-title-group">
              <h2>规则列表</h2>
              <span class="rules-card-sub">当前作用域：{{ scope.label }} · 共 {{ ruleRows.length }} 条</span>
            </div>
            <RuleGlobalSearch :fetch-all="fetchAllRules" @locate="locateRule" />
          </div>
        </template>

        <el-tabs v-model="ruleTab" class="kind-tabs">
          <el-tab-pane label="拦截域名" name="block" />
          <el-tab-pane label="放行白名单" name="allow" />
          <el-tab-pane label="深度扫描域名" name="scan" />
          <el-tab-pane label="网页关键词" name="keyword" />
        </el-tabs>

        <!-- 语法与生效说明（按当前标签精准说明，绝不前后矛盾） -->
        <div class="syntax-callout">
          <template v-if="ruleTab === 'block'">
            <div class="syntax-title">拦截域名写法</div>
            <div class="syntax-items">
              <span><code>example.com</code> 仅精确匹配该域名本身（不含 <code>www.example.com</code> 等子域）</span>
              <span><code>*.example.com</code>（或 <code>.example.com</code> / <code>||example.com^</code>）匹配根域及其全部子域名</span>
              <span><code>/4399/</code> 正则匹配，域名任意位置包含该模式即拦截（<code>.</code> 等特殊字符请写成 <code>\.</code>）</span>
              <span><code>s.example.com/video</code> 路径前缀拦截，仅拦该域名下以 <code>/video</code> 开头的网址，其余路径正常访问；可直接粘贴完整网址自动提取；正则与 <code>||x^</code> 不支持路径前缀</span>
            </div>
          </template>
          <template v-else-if="ruleTab === 'allow'">
            <div class="syntax-title">放行白名单写法</div>
            <div class="syntax-items">
              <span>放行白名单始终优先于拦截规则与深度扫描，命中站点恢复直连不解密</span>
              <span><code>example.com</code> 仅精确匹配该域名本身（不含 <code>www.example.com</code> 等子域）</span>
              <span><code>*.example.com</code>（或 <code>.example.com</code> / <code>||example.com^</code>）匹配根域及其全部子域名；支持 <code>/正则/</code></span>
            </div>
          </template>
          <template v-else-if="ruleTab === 'scan'">
            <div class="syntax-title">深度扫描域名（选择性 HTTPS 解密）</div>
            <div class="syntax-items">
              <span>仅对列表中的域名启用选择性 HTTPS 解密做关键词扫描，其余 HTTPS 网站隧道直连透传，避免影响网银、系统更新等正常服务</span>
              <span><strong>整站覆盖语义：</strong>填写 <code>baidu.com</code> 与 <code>*.baidu.com</code> / <code>.baidu.com</code> 等效，均自动覆盖该域名及其全部子域名</span>
              <span><code>s.example.com/match/</code> 路径前缀 —— 仅扫描该路径下的请求，其余路径原样透传；支持 <code>/正则/</code> 匹配域名（正则与 <code>||x^</code> 均为整域扫描）</span>
            </div>
          </template>
          <template v-else>
            <div class="syntax-title">网页关键词说明（高精度动态扫描）</div>
            <div class="syntax-items">
              <span>HTTPS 网页需将对应站点加入「深度扫描域名」（或在「全局设置与场景」开启全量扫描）后，关键词扫描才会生效</span>
              <span>已启用自动防误杀：自动剥离 <code>&lt;script&gt;</code>/侧边栏/热搜/广告噪音、英文自动匹配完整词边界（如 <code>av</code> 不误伤 <code>java</code>）、搜索 URL 忽略历史残留参数</span>
              <span>支持 <code>词A + 词B</code> 组合词同框命中（如 <code>游戏 + 开始玩</code>），以及逗号分隔的「排除短语」（如 <code>Python游戏,游戏化教学</code>）</span>
              <span>默认<strong>「智能默认」</strong>：网址/标题命中即拦，正文（<code>body</code>）采用多信号加权评分防止单次提及误伤；也可切换为「严格直拦」或「仅审计观察模式」</span>
            </div>
          </template>
        </div>

        <!-- 新增规则工具栏 -->
        <UiToolbar class="add-toolbar">
          <template #filters>
            <template v-if="ruleTab !== 'keyword'">
              <el-input
                v-model="newPattern"
                :disabled="!canEdit"
                :placeholder="patternPlaceholder"
                class="new-pattern-input"
                clearable
                @keyup.enter="addRule"
              />
            </template>
            <template v-else>
              <el-input
                v-model="newPattern"
                :disabled="!canEdit"
                class="new-pattern-input"
                placeholder="输入关键词，支持「词A + 词B」组合词"
                clearable
                @keyup.enter="addRule"
              />
              <el-select v-model="newMatchType" :disabled="!canEdit" style="width: 190px">
                <el-option v-for="opt in MATCH_TYPE_OPTIONS" :key="opt.value" :label="opt.label" :value="opt.value" />
              </el-select>
              <el-select v-model="newSeverity" :disabled="!canEdit" style="width: 150px">
                <el-option v-for="opt in SEVERITY_OPTIONS" :key="opt.value" :label="opt.label" :value="opt.value" />
              </el-select>
              <el-input
                v-model="newExcludeWords"
                :disabled="!canEdit"
                style="width: 230px"
                placeholder="可选排除词，逗号分隔（如 Python游戏）"
                clearable
                @keyup.enter="addRule"
              />
            </template>
          </template>
          <template #right>
            <UiButton variant="primary" :disabled="!canEdit" :loading="adding" @click="addRule">
              添加到「{{ scope.label }}」
            </UiButton>
          </template>
        </UiToolbar>

        <!-- 当前列表筛选 -->
        <div class="filter-row">
          <el-input
            v-model="filterText"
            placeholder="在当前列表筛选（规则 / 备注 / 创建者）"
            clearable
            size="small"
            style="width: 280px"
          />
          <span v-if="filterText" class="filter-count">
            显示 {{ filteredRows.length }} / {{ ruleRows.length }} 条
          </span>
        </div>

        <!-- 移动端卡片列表 -->
        <div v-if="isMobile" class="rule-card-list">
          <MobileListCard v-for="row in filteredRows" :key="row.id" :selected="row.id === flashId">
            <template #title><code>{{ rowText(row) }}</code></template>
            <template #status>
              <el-switch
                :model-value="row.enabled === 1"
                :disabled="!canEdit"
                :loading="rowBusy.isBusy(row.id)"
                @change="(v: any) => onToggle(row, Boolean(v))"
              />
            </template>
            <template #meta>
              <span v-if="ruleTab === 'keyword'">匹配范围：{{ matchTypeLabel(row.match_type) }} · 策略：{{ severityLabel(row.severity) }}</span>
              <span v-if="ruleTab === 'keyword' && row.exclude_words">排除词：{{ row.exclude_words }}</span>
              <span v-if="row.note">备注：{{ row.note }}</span>
              <span v-if="row.created_at">{{ row.created_at }}</span>
            </template>
            <template #actions>
              <el-button v-if="canEdit" size="small" type="primary" link @click="openEdit(row)">编辑</el-button>
              <el-popconfirm v-if="canEdit" title="确定删除该规则？" @confirm="onRemove(row, true)">
                <template #reference>
                  <el-button size="small" type="danger" link :loading="rowBusy.isBusy(row.id)">删除</el-button>
                </template>
              </el-popconfirm>
            </template>
          </MobileListCard>
          <UiEmpty
            v-if="!filteredRows.length"
            :description="filterText ? '没有匹配的规则' : '当前作用域暂无规则'"
          />
        </div>

        <!-- 桌面端表格 -->
        <el-table
          v-else
          ref="tableRef"
          :data="filteredRows"
          :row-class-name="rowClassName"
          stripe
          size="small"
          style="margin-top: 12px"
          @row-contextmenu="onRowContextMenu"
        >
          <el-table-column prop="id" label="ID" width="64" />
          <el-table-column :label="ruleTab === 'keyword' ? '关键词' : '规则'" min-width="200">
            <template #default="{ row }"><code class="rule-code">{{ rowText(row) }}</code></template>
          </el-table-column>
          <el-table-column v-if="ruleTab === 'keyword'" label="匹配范围" width="190">
            <template #default="{ row }">
              <UiBadge :tone="row.match_type === 'body' ? 'warn' : 'brand'">
                {{ matchTypeLabel(row.match_type) }}
              </UiBadge>
            </template>
          </el-table-column>
          <el-table-column v-if="ruleTab === 'keyword'" label="拦截策略" width="150">
            <template #default="{ row }">
              <UiBadge :tone="severityTone(row.severity)">
                {{ severityLabel(row.severity) }}
              </UiBadge>
              <el-tooltip v-if="row.exclude_words" :content="`排除词: ${row.exclude_words}`" placement="top">
                <UiBadge tone="muted" style="margin-left: 4px">含排除</UiBadge>
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="84">
            <template #default="{ row }">
              <el-switch
                :model-value="row.enabled === 1"
                :disabled="!canEdit"
                :loading="rowBusy.isBusy(row.id)"
                @change="(v: any) => onToggle(row, Boolean(v))"
              />
            </template>
          </el-table-column>
          <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip />
          <el-table-column v-if="auth.isAdmin" prop="created_by" label="创建者" width="110" />
          <el-table-column label="添加时间" width="170">
            <template #default="{ row }">{{ row.created_at }}</template>
          </el-table-column>
          <el-table-column v-if="canEdit" label="操作" width="120">
            <template #default="{ row }">
              <UiButton variant="text" size="sm" style="margin-right: 6px" @click="openEdit(row)">编辑</UiButton>
              <UiButton
                variant="text"
                size="sm"
                style="color: var(--bad)"
                :loading="rowBusy.isBusy(row.id)"
                @click="onRemove(row)"
              >
                删除
              </UiButton>
            </template>
          </el-table-column>
          <template #empty>
            <UiEmpty :description="filterText ? '没有匹配的规则' : '当前作用域暂无规则'" />
          </template>
        </el-table>
      </UiCard>
    </div>

    <!-- 右键菜单（统一使用 ContextMenu.vue） -->
    <ContextMenu v-model="ctx.visible" :x="ctx.x" :y="ctx.y" :items="ctxItems" />

    <!-- 编辑规则弹窗 -->
    <el-dialog
      v-model="editVisible"
      :title="ruleTab === 'keyword' ? '编辑网页关键词' : '编辑域名规则'"
      :width="isMobile ? '92%' : '500px'"
    >
      <el-form label-width="84px">
        <el-form-item :label="ruleTab === 'keyword' ? '关键词' : '规则内容'">
          <el-input v-model="editForm.pattern" clearable @keyup.enter="saveEdit" />
        </el-form-item>
        <el-form-item v-if="ruleTab === 'keyword'" label="匹配范围">
          <el-select v-model="editForm.match_type" style="width: 100%">
            <el-option v-for="opt in MATCH_TYPE_OPTIONS" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="ruleTab === 'keyword'" label="拦截策略">
          <el-select v-model="editForm.severity" style="width: 100%">
            <el-option v-for="opt in SEVERITY_OPTIONS" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="ruleTab === 'keyword'" label="排除短语">
          <el-input v-model="editForm.exclude_words" clearable placeholder="逗号分隔，如：Python游戏,游戏化教学" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="editForm.note" clearable placeholder="可选备注" />
        </el-form-item>
      </el-form>
      <template #footer>
        <UiButton @click="editVisible = false">取消</UiButton>
        <UiButton variant="primary" :loading="savingEdit" @click="saveEdit">保存</UiButton>
      </template>
    </el-dialog>

    <!-- 重复规则弹窗 -->
    <DuplicateRuleDialog
      v-model="dup.visible"
      :detail="dup.detail"
      :kind-label="kindLabel"
      :scope-label="scopeLabelOf"
      @locate="locateRule"
      @force="onDupForce"
      @enable="onDupEnable"
    />

    <!-- 单独开关覆盖管理弹窗 -->
    <ControlOverridesDialog
      v-model="overridesDialogOpen"
      :rows="overrideRows"
      :busy="busyResetOverrides"
      @reset-targets="onResetOverrideTargets"
      @reset-all="onResetAllOverrides"
    />

    <!-- 设备最终生效规则预览弹窗 -->
    <el-dialog
      v-model="previewDialogOpen"
      title="设备最终生效规则预览"
      :width="isMobile ? '95%' : '760px'"
      destroy-on-close
    >
      <div class="preview-toolbar">
        <span class="preview-toolbar-label">选择查看设备</span>
        <el-select
          v-model="previewDeviceId"
          filterable
          placeholder="选择一台设备"
          style="flex: 1; max-width: 340px"
          @change="loadEffectivePreview"
        >
          <DeviceOptions :devices="devices">
            <template #default="{ device }">
              <el-option :value="device.id" :label="deviceDisplayName(device)" />
            </template>
          </DeviceOptions>
        </el-select>
        <UiButton size="sm" :loading="previewLoading" :disabled="!previewDeviceId" @click="loadEffectivePreview">
          刷新
        </UiButton>
      </div>

      <div v-loading="previewLoading" class="preview-body">
        <template v-if="previewConfig">
          <div class="preview-summary">
            <div class="preview-stat">
              <span class="preview-stat-label">最终开关</span>
              <UiBadge :tone="previewConfig.enabled ? 'ok' : 'muted'">
                {{ previewConfig.enabled ? '已开启' : '已停用' }}
              </UiBadge>
            </div>
            <div class="preview-stat">
              <span class="preview-stat-label">生效来源</span>
              <span class="preview-stat-val">{{ effectiveSourceLabel(previewConfig.enable_source) }}</span>
            </div>
            <div class="preview-stat">
              <span class="preview-stat-label">拦截动作</span>
              <span class="preview-stat-val">{{ blockActionLabel(previewConfig.settings?.block_action) }}</span>
            </div>
            <div class="preview-stat">
              <span class="preview-stat-label">规则版本</span>
              <code class="preview-stat-val">{{ (previewConfig.rules_version || '—').slice(0, 12) }}</code>
            </div>
          </div>

          <el-tabs v-model="previewTab" class="preview-tabs">
            <el-tab-pane :label="`拦截域名 (${previewConfig.block_rules.length})`" name="block">
              <el-table :data="previewConfig.block_rules" size="small" max-height="320" empty-text="无生效拦截域名">
                <el-table-column label="规则" min-width="220">
                  <template #default="{ row }">
                    <code class="rule-code">{{ row.pattern }}{{ row.path_prefix || '' }}</code>
                  </template>
                </el-table-column>
                <el-table-column label="来源层级" width="120">
                  <template #default="{ row }">
                    <UiBadge :tone="layerTone(row.layer)">{{ layerShortLabel(row.layer) }}</UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip />
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`放行白名单 (${previewConfig.allow_rules.length})`" name="allow">
              <el-table :data="previewConfig.allow_rules" size="small" max-height="320" empty-text="无生效放行白名单">
                <el-table-column label="规则" min-width="220">
                  <template #default="{ row }"><code class="rule-code">{{ row.pattern }}</code></template>
                </el-table-column>
                <el-table-column label="来源层级" width="120">
                  <template #default="{ row }">
                    <UiBadge :tone="layerTone(row.layer)">{{ layerShortLabel(row.layer) }}</UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip />
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`深度扫描 (${previewConfig.scan_rules.length})`" name="scan">
              <el-table :data="previewConfig.scan_rules" size="small" max-height="320" empty-text="无生效深度扫描域名">
                <el-table-column label="规则" min-width="220">
                  <template #default="{ row }">
                    <code class="rule-code">{{ row.pattern }}{{ row.path_prefix || '' }}</code>
                  </template>
                </el-table-column>
                <el-table-column label="来源层级" width="120">
                  <template #default="{ row }">
                    <UiBadge :tone="layerTone(row.layer)">{{ layerShortLabel(row.layer) }}</UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip />
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`网页关键词 (${previewConfig.keyword_rules.length})`" name="keyword">
              <el-table :data="previewConfig.keyword_rules" size="small" max-height="320" empty-text="无生效网页关键词">
                <el-table-column label="关键词" min-width="160">
                  <template #default="{ row }"><code class="rule-code">{{ row.keyword }}</code></template>
                </el-table-column>
                <el-table-column label="匹配范围" width="180">
                  <template #default="{ row }">{{ matchTypeLabel(row.match_type) }}</template>
                </el-table-column>
                <el-table-column label="拦截策略" width="130">
                  <template #default="{ row }">
                    <UiBadge :tone="severityTone(row.severity)">{{ severityLabel(row.severity) }}</UiBadge>
                  </template>
                </el-table-column>
                <el-table-column label="来源层级" width="110">
                  <template #default="{ row }">
                    <UiBadge :tone="layerTone(row.layer)">{{ layerShortLabel(row.layer) }}</UiBadge>
                  </template>
                </el-table-column>
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`临时放行 (${previewConfig.temp_allow.length})`" name="temp_allow">
              <el-table :data="previewConfig.temp_allow" size="small" max-height="320" empty-text="当前无生效中的临时放行">
                <el-table-column label="域名" min-width="180">
                  <template #default="{ row }"><code class="rule-code">{{ row.domain }}</code></template>
                </el-table-column>
                <el-table-column prop="expires_at" label="过期时间" width="180" />
                <el-table-column prop="reason" label="原因" min-width="140" show-overflow-tooltip />
              </el-table>
            </el-tab-pane>
          </el-tabs>
        </template>
        <UiEmpty v-else-if="!previewLoading" description="请选择一台设备查看最终合并后的生效规则" />
      </div>

      <template #footer>
        <UiButton @click="previewDialogOpen = false">关闭</UiButton>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'NgScope' })
import { ref, reactive, computed, onMounted, onActivated, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import ControlScopeSidebar, {
  type ControlLayer,
  type ScopeBadge,
  type ScopeDeviceItem,
} from '@/components/control/ControlScopeSidebar.vue'
import ControlOverrideBar, { type ControlSwitchItem } from '@/components/control/ControlOverrideBar.vue'
import ControlOverridesDialog, { type OverrideRow } from '@/components/control/ControlOverridesDialog.vue'
import { UiCard, UiButton, UiToolbar, UiBadge, UiEmpty } from '@/components/ui'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import DuplicateRuleDialog from '@/components/common/DuplicateRuleDialog.vue'
import RuleGlobalSearch, { type RuleSearchEntry } from '@/components/common/RuleGlobalSearch.vue'
import { useIsMobile } from '@/utils/responsive'
import { useBusyIds } from '@/composables/useBusyIds'
import { useRowFlash } from '@/composables/useRowFlash'
import { extractDupDetail, type DuplicateDetail, type DuplicateEntry } from '@/utils/ruleDedup'
import { createLatestRequest } from '@/utils/latestRequest'
import { useAuthStore } from '@/stores/auth'
import { getGroups, type GroupItem } from '@/api/groups'
import { getDevices, deviceDisplayName, type Device } from '@/api/devices'
import {
  listBlockRules, addBlockRule, removeBlockRule, toggleBlockRule, updateBlockRule,
  listAllowRules, addAllowRule, removeAllowRule, toggleAllowRule, updateAllowRule,
  listScanRules, addScanRule, removeScanRule, toggleScanRule, updateScanRule,
  listKeywords, addKeyword, removeKeyword, toggleKeyword, updateKeyword,
  getEnableOverrides, setEnableOverride, resetEnableOverrides, getNetguardEffective, pushRules,
  type Layer, type MatchType, type KeywordSeverity, type EnableOverrideRow, type NetguardEffectiveConfig,
} from '@/api/netguard'

const RULE_EXPLAIN =
  '开关按「单台设备 > 所属分组 > 全部设备」就近生效；规则逐层叠加，放行白名单始终优先于拦截与扫描。修改后立即保存并通知在线设备自动同步，无需等待逐台确认。'

const MATCH_TYPE_OPTIONS: Array<{ value: MatchType; label: string }> = [
  { value: 'any', label: '网址 + 网页标题' },
  { value: 'url', label: '仅网址' },
  { value: 'title', label: '仅网页标题' },
  { value: 'body', label: '网页正文（需配合深度扫描）' },
]

const MATCH_TYPE_LABELS: Record<string, string> = {
  any: '网址 + 网页标题',
  url: '仅网址',
  title: '仅网页标题',
  body: '网页正文（需配合深度扫描）',
}

function matchTypeLabel(mt?: string): string {
  return MATCH_TYPE_LABELS[mt || 'any'] || mt || '网址 + 网页标题'
}

const SEVERITY_OPTIONS: Array<{ value: KeywordSeverity; label: string }> = [
  { value: 'auto', label: '智能默认' },
  { value: 'strict', label: '严格直拦' },
  { value: 'scored', label: '防误杀评分' },
  { value: 'audit', label: '仅审计观察' },
]

const SEVERITY_LABELS: Record<string, string> = {
  auto: '智能默认',
  strict: '严格直拦',
  scored: '防误杀评分',
  audit: '仅审计观察',
}

function severityLabel(sev?: string): string {
  return SEVERITY_LABELS[sev || 'auto'] || sev || '智能默认'
}

function severityTone(sev?: string): 'ok' | 'warn' | 'bad' | 'brand' | 'muted' {
  if (sev === 'strict') return 'bad'
  if (sev === 'scored') return 'brand'
  if (sev === 'audit') return 'warn'
  return 'muted'
}

const isMobile = useIsMobile(900)
const auth = useAuthStore()
const groups = ref<GroupItem[]>([])
const devices = ref<Device[]>([])

const initGuard = createLatestRequest()
const enableGuard = createLatestRequest()
const rulesGuard = createLatestRequest()
const locateGuard = createLatestRequest()
const previewGuard = createLatestRequest()

let hasMounted = false

// ===== 作用域 =====
const scope = reactive<{ layer: Layer; targetId: string; label: string }>({
  layer: 'global',
  targetId: '',
  label: '全部设备（默认）',
})

const canEdit = computed(() => scope.layer !== 'global' || auth.isAdmin)

const currentDevice = computed(() =>
  scope.layer === 'device' ? devices.value.find((d) => d.id === scope.targetId) : undefined,
)
const isCurrentBigscreen = computed(() => Boolean(currentDevice.value?.is_bigscreen))

const sidebarDevices = computed<ScopeDeviceItem[]>(() =>
  devices.value.map((d) => ({
    id: d.id,
    device_name: deviceDisplayName(d),
    name: d.name,
    ip_address: d.ip,
    status: d.online ? 'online' : 'offline',
    group_id: d.group_id ?? null,
    group_name: d.group_name,
    is_bigscreen: d.is_bigscreen,
  })),
)

function onScopeSelect(payload: { layer: ControlLayer; targetId: string; label: string }) {
  locateGuard.invalidate()
  scope.layer = payload.layer
  scope.targetId = payload.targetId
  scope.label = payload.label
  reloadRules()
}

// ===== 启用开关与层级继承 =====
const enableInfo = ref<{ global_enabled: boolean; overrides: EnableOverrideRow[] }>({
  global_enabled: false,
  overrides: [],
})
const busyEnable = ref(false)
const syncing = ref(false)

function findOverride(layer: string, tid: string) {
  return enableInfo.value.overrides.find((o) => o.layer === layer && o.target_id === tid)
}

function deviceGroupId(did: string): string {
  const d = devices.value.find((x) => x.id === did)
  return d?.group_id != null ? String(d.group_id) : ''
}

function groupNameById(gid: string): string {
  return groups.value.find((g) => String(g.id) === gid)?.name || `分组 ${gid}`
}

const parentLabel = computed(() => {
  if (scope.layer === 'group') return '默认'
  if (scope.layer === 'device') {
    return deviceGroupId(scope.targetId) ? '所属分组' : '默认'
  }
  return '上级'
})

const inheritancePath = computed(() => {
  if (scope.layer === 'global') return ''
  if (scope.layer === 'group') return `全部设备（默认） → ${scope.label}`
  const gid = deviceGroupId(scope.targetId)
  if (gid) return `全部设备（默认） → ${groupNameById(gid)} → ${scope.label}`
  return `全部设备（默认） → ${scope.label}`
})

const currentOverrideValue = computed<boolean | null>(() => {
  if (scope.layer === 'global') return enableInfo.value.global_enabled
  const o = findOverride(scope.layer, scope.targetId)
  return o ? o.enabled : null
})

const effectiveState = computed<{ enabled: boolean; source: 'global' | 'group' | 'device' | 'bigscreen' }>(() => {
  if (scope.layer === 'global') {
    return { enabled: enableInfo.value.global_enabled, source: 'global' }
  }
  if (scope.layer === 'group') {
    const o = findOverride('group', scope.targetId)
    return o
      ? { enabled: o.enabled, source: 'group' }
      : { enabled: enableInfo.value.global_enabled, source: 'global' }
  }
  if (isCurrentBigscreen.value) {
    return { enabled: false, source: 'bigscreen' }
  }
  const dev = findOverride('device', scope.targetId)
  if (dev) return { enabled: dev.enabled, source: 'device' }
  const gid = deviceGroupId(scope.targetId)
  const grp = gid ? findOverride('group', gid) : undefined
  if (grp) return { enabled: grp.enabled, source: 'group' }
  return { enabled: enableInfo.value.global_enabled, source: 'global' }
})

const summaryLine = computed(() => {
  if (scope.layer === 'global') {
    return '控制所有未单独设置的设备；不会改动已单独设置的分组或设备'
  }
  if (scope.layer === 'group') {
    if (currentOverrideValue.value === null) {
      return '当前开关跟随全部设备默认设置，本分组的域名与关键词规则将叠加生效'
    }
    return currentOverrideValue.value
      ? '已为本分组单独开启网络管控，不受全部设备总开关变化影响'
      : '已为本分组单独停用网络管控，不受全部设备总开关变化影响'
  }
  if (isCurrentBigscreen.value) return ''
  if (currentOverrideValue.value === null) {
    const gid = deviceGroupId(scope.targetId)
    return gid
      ? '当前开关跟随所属分组设置，本设备单独配置的规则将叠加生效'
      : '当前开关跟随全部设备默认设置，本设备单独配置的规则将叠加生效'
  }
  return currentOverrideValue.value
    ? '已为本设备单独开启网络管控，不受上级开关变化影响'
    : '已为本设备单独停用网络管控，不受上级开关变化影响'
})

const controlSwitches = computed<ControlSwitchItem[]>(() => [
  {
    key: 'enabled',
    label: '网络管控开关',
    effectiveValue: effectiveState.value.enabled,
    effectiveSource: effectiveState.value.source,
    overrideValue: currentOverrideValue.value,
    disabled: busyEnable.value || !canEdit.value,
  },
])

const globalSidebarBadge = computed<ScopeBadge>(() => ({
  text: enableInfo.value.global_enabled ? '已开启' : '已停用',
  tone: enableInfo.value.global_enabled ? 'ok' : 'muted',
}))

const sidebarBadges = computed<Record<string, ScopeBadge | undefined>>(() => {
  const map: Record<string, ScopeBadge | undefined> = {}
  for (const o of enableInfo.value.overrides) {
    if (o.layer === 'group' || o.layer === 'device') {
      map[`${o.layer}:${o.target_id}`] = o.enabled
        ? { text: '单独开启', tone: 'ok' }
        : { text: '单独停用', tone: 'bad' }
    }
  }
  return map
})

const visibleGroupIdSet = computed(() => new Set(groups.value.map((g) => String(g.id))))
const visibleDeviceIdSet = computed(() => new Set(devices.value.map((d) => d.id)))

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
      const d = devices.value.find((x) => x.id === o.target_id)
      name = d ? deviceDisplayName(d) : o.target_id
      const parts: string[] = []
      if (d?.group_name) parts.push(d.group_name)
      else if (d?.group_id != null) parts.push(groupNameById(String(d.group_id)))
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

async function onSwitchChange(payload: { key: string; value: boolean | null }) {
  if (!canEdit.value) {
    ElMessage.warning('教师账号不可修改全部设备默认开关')
    return
  }
  if (busyEnable.value) return
  busyEnable.value = true
  try {
    await setEnableOverride({
      layer: scope.layer,
      target_id: scope.targetId,
      enabled: payload.value,
    })
    await loadEnable()
    ElMessage.success('已保存，正在通知在线设备同步')
  } catch (e: any) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message || e))
    await loadEnable()
  } finally {
    busyEnable.value = false
  }
}

async function onManualSync() {
  if (syncing.value) return
  syncing.value = true
  try {
    if (scope.layer === 'group') {
      await pushRules({ group_ids: [Number(scope.targetId)] })
    } else if (scope.layer === 'device') {
      await pushRules({ device_ids: [scope.targetId] })
    } else if (auth.isAdmin) {
      await pushRules({})
    } else {
      const gids = groups.value.map((g) => g.id)
      const dids = devices.value.map((d) => d.id)
      await pushRules(gids.length ? { group_ids: gids } : { device_ids: dids })
    }
    ElMessage.success('已通知在线设备同步（离线设备上线后自动拉取）')
  } catch (e: any) {
    ElMessage.error('通知同步失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    syncing.value = false
  }
}

// ===== 覆盖管理弹窗 =====
const overridesDialogOpen = ref(false)
const busyResetOverrides = ref(false)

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

// ===== 设备生效规则预览弹窗 =====
const previewDialogOpen = ref(false)
const previewDeviceId = ref('')
const previewLoading = ref(false)
const previewConfig = ref<NetguardEffectiveConfig | null>(null)
const previewTab = ref('block')

function pickDefaultPreviewDevice(): string {
  if (scope.layer === 'device' && scope.targetId) return scope.targetId
  const nonBig = devices.value.filter((d) => !d.is_bigscreen)
  if (scope.layer === 'group' && scope.targetId) {
    const inGroup = nonBig.filter((d) => String(d.group_id ?? '') === scope.targetId)
    const onlineInGroup = inGroup.find((d) => d.online)
    if (onlineInGroup) return onlineInGroup.id
    if (inGroup[0]) return inGroup[0].id
  }
  const onlineNonBig = nonBig.find((d) => d.online)
  if (onlineNonBig) return onlineNonBig.id
  if (nonBig[0]) return nonBig[0].id
  return devices.value[0]?.id || ''
}

function openPreviewDialog() {
  previewDeviceId.value = pickDefaultPreviewDevice()
  previewTab.value = 'block'
  previewDialogOpen.value = true
  if (previewDeviceId.value) {
    loadEffectivePreview()
  } else {
    previewConfig.value = null
  }
}

async function loadEffectivePreview() {
  const did = previewDeviceId.value
  if (!did) {
    previewConfig.value = null
    return
  }
  const token = previewGuard.next()
  previewLoading.value = true
  try {
    const res: any = await getNetguardEffective(did)
    if (!previewGuard.isCurrent(token)) return
    previewConfig.value = res?.config || null
  } catch (e: any) {
    if (!previewGuard.isCurrent(token)) return
    previewConfig.value = null
    ElMessage.error('加载设备生效规则失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    if (previewGuard.isCurrent(token)) previewLoading.value = false
  }
}

function effectiveSourceLabel(src?: string): string {
  if (src === 'device') return '本设备单独设置'
  if (src === 'group') return '所属分组设置'
  if (src === 'bigscreen') return '大屏自动豁免'
  return '全部设备默认'
}

function blockActionLabel(act?: string): string {
  const map: Record<string, string> = {
    show_page: '显示拦截页',
    close_tab: '关闭标签页',
    close_browser: '关闭浏览器',
    redirect: '重定向',
  }
  return map[act || 'show_page'] || act || '显示拦截页'
}

function layerShortLabel(layer: Layer): string {
  if (layer === 'global') return '全部设备'
  if (layer === 'group') return '分组'
  return '单台设备'
}

function layerTone(layer: Layer): 'muted' | 'brand' | 'ok' {
  if (layer === 'global') return 'muted'
  if (layer === 'group') return 'brand'
  return 'ok'
}

// ===== 规则 CRUD =====
type RuleKind = 'block' | 'allow' | 'scan' | 'keyword'
const ruleTab = ref<RuleKind>('block')
const ruleRows = ref<any[]>([])
const newPattern = ref('')
const newMatchType = ref<MatchType>('any')
const newSeverity = ref<KeywordSeverity>('auto')
const newExcludeWords = ref('')
const adding = ref(false)
const rowBusy = useBusyIds()

const patternPlaceholder = computed(() => {
  if (ruleTab.value === 'scan') {
    return '输入扫描域名，如 baidu.com / *.bilibili.com / s.example.com/match/'
  }
  if (ruleTab.value === 'block') {
    return '输入拦截域名或网址，如 example.com / *.game.com / s.example.com/video / 可直接粘贴完整网址'
  }
  return '输入放行域名，如 school.edu.cn / *.cnki.net / /edu\\.cn$/'
})

// ===== 查重与定位 =====
const tableRef = ref()
const { flashId, rowClassName, flash } = useRowFlash(tableRef)
const dup = reactive({
  visible: false,
  detail: null as DuplicateDetail | null,
  retry: null as null | (() => Promise<void>),
})

const KIND_LABELS: Record<string, string> = {
  block: '拦截域名',
  allow: '放行白名单',
  scan: '深度扫描域名',
  keyword: '网页关键词',
}
function kindLabel(kind: string) { return KIND_LABELS[kind] || kind }

function scopeName(layer: Layer, tid: string): string {
  if (layer === 'global') return '全部设备（默认）'
  if (layer === 'group') return groups.value.find((g) => String(g.id) === tid)?.name || `分组 ${tid}`
  const d = devices.value.find((x) => x.id === tid)
  return d ? deviceDisplayName(d) : tid
}

function scopeLabelOf(e: { layer: Layer; target_id: string }): string {
  if (e.layer === 'global') return '全部设备（默认）'
  if (e.layer === 'group') return '分组 · ' + scopeName('group', e.target_id)
  return '设备 · ' + scopeName('device', e.target_id)
}

async function locateRule(entry: { kind: string; layer: Layer; target_id: string; id: number }) {
  const token = locateGuard.next()
  dup.visible = false
  scope.layer = entry.layer
  scope.targetId = entry.target_id
  scope.label = scopeName(entry.layer, entry.target_id)
  filterText.value = ''
  ruleTab.value = entry.kind as RuleKind
  const applied = await reloadRules()
  if (!applied || !locateGuard.isCurrent(token)) return
  const found = ruleRows.value.some((r) => r.id === entry.id)
  if (!found) {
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
    if (!onDupCaught(e, retry)) { /* 非查重错误：全局拦截器已提示 */ }
  }
}

async function onDupEnable(e: DuplicateEntry) {
  dup.visible = false
  try {
    await toggleFns[e.kind as RuleKind](e.id, true)
    ElMessage.success('已启用已有规则')
    await locateRule(e)
  } catch { /* 全局拦截器已提示 */ }
}

const listFns: Record<RuleKind, any> = {
  block: listBlockRules,
  allow: listAllowRules,
  scan: listScanRules,
  keyword: listKeywords,
}
const removeFns: Record<RuleKind, any> = {
  block: removeBlockRule,
  allow: removeAllowRule,
  scan: removeScanRule,
  keyword: removeKeyword,
}
const toggleFns: Record<RuleKind, any> = {
  block: toggleBlockRule,
  allow: toggleAllowRule,
  scan: toggleScanRule,
  keyword: toggleKeyword,
}
const updateDomainFns: Record<'block' | 'allow' | 'scan', any> = {
  block: updateBlockRule,
  allow: updateAllowRule,
  scan: updateScanRule,
}

function rowText(row: any) {
  if (ruleTab.value === 'keyword') return row.keyword
  return (row.pattern || '') + (ruleTab.value === 'scan' || ruleTab.value === 'block' ? (row.path_prefix || '') : '')
}

async function reloadRules(): Promise<boolean> {
  const token = rulesGuard.next()
  const params = { layer: scope.layer, target_id: scope.targetId || undefined }
  const kind = ruleTab.value
  try {
    const res: any = await listFns[kind](params)
    if (!rulesGuard.isCurrent(token)) return false
    ruleRows.value = res.rules || []
    return true
  } catch {
    return false
  }
}

const filterText = ref('')
const filteredRows = computed(() => {
  const s = filterText.value.trim().toLowerCase()
  if (!s) return ruleRows.value
  return ruleRows.value.filter(
    (r) =>
      rowText(r).toLowerCase().includes(s) ||
      String(r.note || '').toLowerCase().includes(s) ||
      String(r.created_by || '').toLowerCase().includes(s),
  )
})

async function fetchAllRules(): Promise<RuleSearchEntry[]> {
  const [b, a, s, k]: any[] = await Promise.all([
    listBlockRules(),
    listAllowRules(),
    listScanRules(),
    listKeywords(),
  ])
  const dom = (kind: string, rows: any[]) =>
    rows.map((r: any) => ({
      id: r.id,
      kind,
      kindLabel: kindLabel(kind),
      layer: r.layer,
      target_id: r.target_id,
      text: (r.pattern || '') + (r.path_prefix || ''),
      enabled: r.enabled,
      note: r.note,
      scopeLabel: scopeLabelOf(r),
    }))
  return [
    ...dom('block', b.rules || []),
    ...dom('allow', a.rules || []),
    ...dom('scan', s.rules || []),
    ...(k.rules || []).map((r: any) => ({
      id: r.id,
      kind: 'keyword',
      kindLabel: kindLabel('keyword'),
      layer: r.layer,
      target_id: r.target_id,
      text: r.keyword,
      enabled: r.enabled,
      note: r.note,
      scopeLabel: scopeLabelOf(r),
    })),
  ]
}

async function doAdd(p: string, force: boolean) {
  const base = { layer: scope.layer, target_id: scope.targetId, force }
  if (ruleTab.value === 'block') await addBlockRule({ pattern: p, ...base })
  else if (ruleTab.value === 'allow') await addAllowRule({ pattern: p, ...base })
  else if (ruleTab.value === 'scan') await addScanRule({ pattern: p, ...base })
  else await addKeyword({
    keyword: p,
    match_type: newMatchType.value,
    severity: newSeverity.value,
    exclude_words: newExcludeWords.value.trim(),
    ...base,
  })
  ElMessage.success('已保存，正在通知在线设备同步')
  newPattern.value = ''
  newExcludeWords.value = ''
  await reloadRules()
}

async function addRule() {
  if (!canEdit.value || adding.value) return
  const p = newPattern.value.trim()
  if (!p) {
    ElMessage.warning('请输入规则内容')
    return
  }
  adding.value = true
  try {
    await doAdd(p, false)
  } catch (e: any) {
    if (!onDupCaught(e, () => doAdd(p, true))) { /* 非查重错误：全局拦截器已提示 */ }
  } finally {
    adding.value = false
  }
}

async function onToggle(row: any, v: boolean) {
  if (!canEdit.value) return
  await rowBusy.run(row.id, async () => {
    try {
      await toggleFns[ruleTab.value](row.id, v)
      row.enabled = v ? 1 : 0
      ElMessage.success(v ? '已启用并通知在线设备同步' : '已停用并通知在线设备同步')
    } catch { /* ignored */ }
  })
}

async function onRemove(row: any, skipConfirm = false) {
  if (!canEdit.value) return
  if (!skipConfirm) {
    try {
      await ElMessageBox.confirm(`确定删除规则「${rowText(row)}」吗？`, '删除确认', { type: 'warning' })
    } catch {
      return
    }
  }
  await rowBusy.run(row.id, async () => {
    try {
      await removeFns[ruleTab.value](row.id)
      ElMessage.success('已删除，正在通知在线设备同步')
      await reloadRules()
    } catch { /* ignored */ }
  })
}

// ===== 编辑弹窗 =====
const editVisible = ref(false)
const savingEdit = ref(false)
const editId = ref(0)
const editForm = reactive<{ pattern: string; match_type: MatchType; severity: KeywordSeverity; exclude_words: string; note: string }>({
  pattern: '',
  match_type: 'any',
  severity: 'auto',
  exclude_words: '',
  note: '',
})

function openEdit(row: any) {
  if (!canEdit.value) return
  editId.value = row.id
  editForm.pattern = rowText(row)
  editForm.match_type = row.match_type || 'any'
  editForm.severity = row.severity || 'auto'
  editForm.exclude_words = row.exclude_words || ''
  editForm.note = row.note || ''
  editVisible.value = true
}

async function doSaveEdit(force: boolean) {
  const p = editForm.pattern.trim()
  if (ruleTab.value === 'keyword') {
    await updateKeyword(editId.value, {
      keyword: p,
      match_type: editForm.match_type,
      severity: editForm.severity,
      exclude_words: editForm.exclude_words.trim(),
      layer: scope.layer,
      target_id: scope.targetId,
      note: editForm.note,
      force,
    })
  } else {
    await updateDomainFns[ruleTab.value](editId.value, {
      pattern: p,
      layer: scope.layer,
      target_id: scope.targetId,
      note: editForm.note,
      force,
    })
  }
  ElMessage.success('已保存，正在通知在线设备同步')
  editVisible.value = false
  await reloadRules()
}

async function saveEdit() {
  if (!canEdit.value || savingEdit.value) return
  const p = editForm.pattern.trim()
  if (!p) {
    ElMessage.warning('请输入规则内容')
    return
  }
  savingEdit.value = true
  try {
    await doSaveEdit(false)
  } catch (e: any) {
    if (!onDupCaught(e, () => doSaveEdit(true))) { /* 非查重错误：全局拦截器已提示 */ }
  } finally {
    savingEdit.value = false
  }
}

// ===== 右键菜单（强制使用 ContextMenu.vue） =====
const ctx = reactive({ visible: false, x: 0, y: 0, row: null as any })
const ctxItems = computed<ContextMenuItem[]>(() => [
  {
    label: '编辑',
    disabled: !canEdit.value,
    action: () => { if (ctx.row) openEdit(ctx.row) },
  },
  {
    label: ctx.row?.enabled ? '停用' : '启用',
    disabled: !canEdit.value,
    action: () => { if (ctx.row) onToggle(ctx.row, !ctx.row.enabled) },
  },
  { separator: true },
  {
    label: '删除',
    danger: true,
    disabled: !canEdit.value,
    action: () => { if (ctx.row) onRemove(ctx.row) },
  },
])

function onRowContextMenu(row: any, _col: any, e: MouseEvent) {
  e.preventDefault()
  ctx.x = e.clientX
  ctx.y = e.clientY
  ctx.row = row
  ctx.visible = true
}

watch(ruleTab, reloadRules)

async function refreshAll(selectDefaultForTeacher = false) {
  const token = initGuard.next()
  try {
    const [g, d]: any[] = await Promise.all([getGroups(), getDevices()])
    if (!initGuard.isCurrent(token)) return
    groups.value = g.groups || []
    devices.value = d.devices || []
  } catch { /* ignored */ }
  if (!initGuard.isCurrent(token)) return

  if (selectDefaultForTeacher && !auth.isAdmin && scope.layer === 'global') {
    if (groups.value.length > 0) {
      scope.layer = 'group'
      scope.targetId = String(groups.value[0].id)
      scope.label = groups.value[0].name
    } else {
      const firstRegular = devices.value.find((d) => !d.is_bigscreen) || devices.value[0]
      if (firstRegular) {
        scope.layer = 'device'
        scope.targetId = firstRegular.id
        scope.label = deviceDisplayName(firstRegular)
      }
    }
  }
  await Promise.all([loadEnable(), reloadRules()])
}

onMounted(async () => {
  await refreshAll(true)
  hasMounted = true
})

onActivated(() => {
  if (!hasMounted) return
  refreshAll(false)
})
</script>

<style scoped lang="scss">
.ng-scope-layout {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}

.ng-scope-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.readonly-banner {
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 14px;
  font-size: 13px;
  color: var(--ink-500);
}

.rules-card {
  width: 100%;
}

.rules-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  width: 100%;
}

.rules-card-title-group {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;

  h2 {
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    color: var(--ink-900);
  }
}

.rules-card-sub {
  font-size: 12px;
  color: var(--ink-400);
}

.kind-tabs {
  :deep(.el-tabs__header) {
    margin: 0 0 12px;
  }
  :deep(.el-tabs__item) {
    font-size: 13.5px;
    font-weight: 600;
  }
}

.syntax-callout {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
  font-size: 12.5px;
  color: var(--ink-600);
  line-height: 1.65;
}

.syntax-title {
  font-weight: 600;
  color: var(--ink-900);
  margin-bottom: 4px;
}

.syntax-items {
  display: flex;
  flex-direction: column;
  gap: 2px;

  code {
    background: var(--surface);
    border: 1px solid var(--line-soft);
    padding: 0 5px;
    border-radius: 4px;
    font-family: Consolas, Menlo, monospace;
    font-size: 12px;
    color: var(--ink-900);
  }
}

.add-toolbar {
  margin-bottom: 10px;
}

.new-pattern-input {
  flex: 1;
  min-width: 220px;
}

.filter-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.filter-count {
  font-size: 12px;
  color: var(--ink-400);
}

.rule-code {
  font-family: Consolas, Menlo, monospace;
  font-size: 12.5px;
  color: var(--ink-900);
  word-break: break-all;
}

.rule-card-list {
  margin-top: 12px;
}

.preview-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.preview-toolbar-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-700);
}

.preview-body {
  min-height: 180px;
}

.preview-summary {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
  margin-bottom: 14px;
}

.preview-stat {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: flex-start;
}

.preview-stat-label {
  font-size: 12px;
  color: var(--ink-400);
}

.preview-stat-val {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.preview-tabs {
  :deep(.el-tabs__header) {
    margin-bottom: 10px;
  }
}

@media (max-width: 960px) {
  .ng-scope-layout {
    flex-direction: column;
  }

  .ng-scope-main {
    width: 100%;
  }

  .preview-summary {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
