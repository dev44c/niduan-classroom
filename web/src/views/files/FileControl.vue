<template>
  <ControlPageShell
    title="文件管控"
    subtitle="按全部设备、分组或单台设备配置文件拦截、例外目录与单文件锁定，修改后自动通知客户端同步"
  >
    <div class="fc-layout">
      <!-- 移动端顶部范围切换条 + 抽屉 -->
      <div v-if="isMobile" class="fc-mobile-scope-bar">
        <div class="fc-mobile-scope-info">
          <span class="fc-mobile-scope-k">当前范围</span>
          <strong class="fc-mobile-scope-v">{{ scope.label }}</strong>
        </div>
        <UiButton size="sm" @click="scopeDrawerOpen = true">切换范围</UiButton>
      </div>

      <el-drawer
        v-if="isMobile"
        v-model="scopeDrawerOpen"
        title="切换管控范围"
        direction="ltr"
        size="min(320px, 86vw)"
        append-to-body
        class="fc-scope-drawer"
      >
        <ControlScopeSidebar
          :selected-layer="scope.layer"
          :selected-target-id="scope.targetId"
          :groups="groups"
          :devices="sidebarDevices"
          :show-global="true"
          :global-badge="globalSidebarBadge"
          :badges="sidebarBadges"
          :rule-counts="ruleCounts"
          :override-count="scopedOverrides.length"
          @select="onMobileScopeSelect"
          @manage-overrides="onMobileManageOverrides"
        />
      </el-drawer>

      <!-- 桌面端左侧三层作用域导航 -->
      <ControlScopeSidebar
        v-else
        :selected-layer="scope.layer"
        :selected-target-id="scope.targetId"
        :groups="groups"
        :devices="sidebarDevices"
        :show-global="true"
        :global-badge="globalSidebarBadge"
        :badges="sidebarBadges"
        :rule-counts="ruleCounts"
        :override-count="scopedOverrides.length"
        @select="onScopeSelect"
        @manage-overrides="overridesDialogVisible = true"
      />

      <!-- 右侧主内容区 -->
      <div class="fc-main">
        <ControlOverrideBar
          :layer="scope.layer"
          :scope-label="scope.label"
          :parent-label="parentLabel"
          :inheritance-path="inheritancePath"
          :summary-line="summaryLine"
          :rule-explain="RULE_EXPLAIN"
          :switches="overrideSwitches"
          :override-count="scopedOverrides.length"
          :can-edit="canEdit"
          :can-preview="devices.length > 0"
          :show-sync="true"
          :syncing="syncingNow"
          :is-bigscreen="isSelectedBigscreen"
          @change-switch="onSwitchChange"
          @manage-overrides="overridesDialogVisible = true"
          @preview="openEffectivePreview"
          @sync="handleSyncNow"
        />

        <UiCard class="fc-card">
          <template #header>
            <div class="fc-card-head">
              <div class="fc-card-head-left">
                <span class="fc-card-title">规则与锁定管理</span>
                <UiBadge v-if="!canEdit" tone="warn">只读 · 仅管理员可编辑全部设备规则</UiBadge>
              </div>
              <RuleGlobalSearch :fetch-all="fetchAllRules" @locate="locateRule" />
            </div>
          </template>

          <el-tabs v-model="activeTab" class="fc-tabs">
            <!-- Tab 1: 拦截规则 -->
            <el-tab-pane :label="`拦截规则 (${rules.length})`" name="rules">
              <div class="fc-tip">
                <span>
                  按扩展名（如 <code>sb3</code>、<code>exe</code>，不含点号）或文件名关键词拦截目标文件。
                  <strong>文件名关键词至少需要 2 个字符</strong>（避免单字命中范围过宽）。
                </span>
              </div>

              <UiToolbar v-if="canEdit">
                <template #filters>
                  <el-select v-model="ruleType" class="fc-type-select" style="width: 136px">
                    <el-option label="扩展名" value="ext" />
                    <el-option label="文件名关键词" value="keyword" />
                  </el-select>
                  <el-input
                    v-model="newRulePattern"
                    :placeholder="ruleType === 'ext' ? '扩展名，如 sb3、exe（不含点）' : '文件名关键词（至少 2 个字符），如 植物大战'"
                    class="fc-pattern-input"
                    clearable
                    @keyup.enter="addRule"
                  />
                </template>
                <template #right>
                  <UiButton variant="primary" :loading="addingRule" @click="addRule">
                    添加到「{{ scope.label }}」
                  </UiButton>
                </template>
              </UiToolbar>

              <div class="fc-filter-row">
                <el-input
                  v-model="ruleFilter"
                  class="fc-filter-input"
                  placeholder="在当前列表过滤（模式 / 备注 / 创建者）"
                  clearable
                  size="small"
                  style="width: 280px"
                />
                <span v-if="ruleFilter" class="fc-filter-count">{{ filteredRules.length }} / {{ rules.length }}</span>
              </div>

              <div v-if="isMobile" v-loading="loadingRules" class="fc-mobile-list">
                <MobileListCard
                  v-for="row in filteredRules"
                  :key="row.id"
                  class="stack-actions-card"
                >
                  <template #title>
                    <code class="fc-code">{{ row.pattern }}</code>
                  </template>
                  <template #status>
                    <div class="fc-mobile-status">
                      <UiBadge :tone="row.rule_type === 'ext' ? 'warn' : 'brand'">
                        {{ row.rule_type === 'ext' ? '扩展名' : '关键词' }}
                      </UiBadge>
                      <el-switch
                        :model-value="row.enabled === 1"
                        size="small"
                        :disabled="!canEdit"
                        :loading="ruleBusy.isBusy(row.id)"
                        @change="(v: any) => toggleRule(row, Boolean(v))"
                      />
                    </div>
                  </template>
                  <template #meta>
                    <span v-if="row.note">备注: {{ row.note }}</span>
                    <span v-if="auth.isAdmin && row.created_by">创建者: {{ row.created_by }}</span>
                  </template>
                  <template v-if="canEdit" #actions>
                    <UiButton variant="text" size="sm" @click="openEditRule(row)">编辑</UiButton>
                    <UiButton
                      variant="text"
                      size="sm"
                      class="btn-danger-text"
                      :loading="ruleBusy.isBusy(row.id)"
                      @click="removeRule(row)"
                    >
                      删除
                    </UiButton>
                  </template>
                </MobileListCard>
                <UiEmpty v-if="!loadingRules && filteredRules.length === 0" description="该作用域暂无拦截规则" />
              </div>

              <el-table
                v-else
                ref="ruleTableRef"
                :data="filteredRules"
                :row-class-name="ruleFlash.rowClassName"
                v-loading="loadingRules"
                stripe
                @row-contextmenu="onRuleContextMenu"
              >
                <el-table-column label="类型" width="100">
                  <template #default="{ row }">
                    <UiBadge :tone="row.rule_type === 'ext' ? 'warn' : 'brand'">
                      {{ row.rule_type === 'ext' ? '扩展名' : '关键词' }}
                    </UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="pattern" label="模式" min-width="180" show-overflow-tooltip>
                  <template #default="{ row }">
                    <code class="fc-code">{{ row.pattern }}</code>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="140" show-overflow-tooltip>
                  <template #default="{ row }">{{ row.note || '—' }}</template>
                </el-table-column>
                <el-table-column v-if="auth.isAdmin" prop="created_by" label="创建者" width="110" show-overflow-tooltip />
                <el-table-column label="启用" width="84">
                  <template #default="{ row }">
                    <el-switch
                      :model-value="row.enabled === 1"
                      :disabled="!canEdit"
                      :loading="ruleBusy.isBusy(row.id)"
                      @change="(v: any) => toggleRule(row, Boolean(v))"
                    />
                  </template>
                </el-table-column>
                <el-table-column v-if="canEdit" label="操作" width="120" align="right">
                  <template #default="{ row }">
                    <UiButton variant="text" size="sm" @click="openEditRule(row)">编辑</UiButton>
                    <UiButton
                      variant="text"
                      size="sm"
                      class="btn-danger-text"
                      :loading="ruleBusy.isBusy(row.id)"
                      @click="removeRule(row)"
                    >
                      删除
                    </UiButton>
                  </template>
                </el-table-column>
                <template #empty>
                  <UiEmpty description="该作用域暂无拦截规则" />
                </template>
              </el-table>
            </el-tab-pane>

            <!-- Tab 2: 例外目录 -->
            <el-tab-pane :label="`例外目录 (${exceptions.length})`" name="exceptions">
              <div class="fc-tip">
                <span>命中例外目录的文件不受任何层级的拦截规则限制（白名单优先），支持 ~desktop、~documents、%USERPROFILE% 等便携路径</span>
              </div>

              <UiToolbar v-if="canEdit">
                <template #filters>
                  <el-input
                    v-model="newExcDirPath"
                    placeholder="目录路径，如 C:\ClassFiles、~desktop\作业、%USERPROFILE%\Documents"
                    class="fc-pattern-input"
                    clearable
                    @keyup.enter="addExc"
                  />
                </template>
                <template #right>
                  <UiButton variant="primary" :loading="addingExc" @click="addExc">
                    添加到「{{ scope.label }}」
                  </UiButton>
                </template>
              </UiToolbar>

              <div class="fc-filter-row">
                <el-input
                  v-model="excFilter"
                  class="fc-filter-input"
                  placeholder="在当前列表过滤（目录 / 备注 / 创建者）"
                  clearable
                  size="small"
                  style="width: 280px"
                />
                <span v-if="excFilter" class="fc-filter-count">{{ filteredExceptions.length }} / {{ exceptions.length }}</span>
              </div>

              <div v-if="isMobile" v-loading="loadingExc" class="fc-mobile-list">
                <MobileListCard
                  v-for="row in filteredExceptions"
                  :key="row.id"
                  class="stack-actions-card"
                >
                  <template #title>
                    <code class="fc-code fc-code-wrap">{{ row.dir_path }}</code>
                  </template>
                  <template #status>
                    <el-switch
                      :model-value="row.enabled === 1"
                      size="small"
                      :disabled="!canEdit"
                      :loading="excBusy.isBusy(row.id)"
                      @change="(v: any) => toggleExc(row, Boolean(v))"
                    />
                  </template>
                  <template #meta>
                    <span v-if="row.note">备注: {{ row.note }}</span>
                    <span v-if="auth.isAdmin && row.created_by">创建者: {{ row.created_by }}</span>
                  </template>
                  <template v-if="canEdit" #actions>
                    <UiButton variant="text" size="sm" @click="openEditExc(row)">编辑</UiButton>
                    <UiButton
                      variant="text"
                      size="sm"
                      class="btn-danger-text"
                      :loading="excBusy.isBusy(row.id)"
                      @click="removeExc(row)"
                    >
                      删除
                    </UiButton>
                  </template>
                </MobileListCard>
                <UiEmpty v-if="!loadingExc && filteredExceptions.length === 0" description="该作用域暂无例外目录" />
              </div>

              <el-table
                v-else
                ref="excTableRef"
                :data="filteredExceptions"
                :row-class-name="excFlash.rowClassName"
                v-loading="loadingExc"
                stripe
                @row-contextmenu="onExcContextMenu"
              >
                <el-table-column prop="dir_path" label="目录路径" min-width="240" show-overflow-tooltip>
                  <template #default="{ row }">
                    <code class="fc-code">{{ row.dir_path }}</code>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="140" show-overflow-tooltip>
                  <template #default="{ row }">{{ row.note || '—' }}</template>
                </el-table-column>
                <el-table-column v-if="auth.isAdmin" prop="created_by" label="创建者" width="110" show-overflow-tooltip />
                <el-table-column label="启用" width="84">
                  <template #default="{ row }">
                    <el-switch
                      :model-value="row.enabled === 1"
                      :disabled="!canEdit"
                      :loading="excBusy.isBusy(row.id)"
                      @change="(v: any) => toggleExc(row, Boolean(v))"
                    />
                  </template>
                </el-table-column>
                <el-table-column v-if="canEdit" label="操作" width="120" align="right">
                  <template #default="{ row }">
                    <UiButton variant="text" size="sm" @click="openEditExc(row)">编辑</UiButton>
                    <UiButton
                      variant="text"
                      size="sm"
                      class="btn-danger-text"
                      :loading="excBusy.isBusy(row.id)"
                      @click="removeExc(row)"
                    >
                      删除
                    </UiButton>
                  </template>
                </el-table-column>
                <template #empty>
                  <UiEmpty description="该作用域暂无例外目录" />
                </template>
              </el-table>
            </el-tab-pane>

            <!-- Tab 3: 单文件锁定 -->
            <el-tab-pane :label="`单文件锁定 (${visibleLocks.length})`" name="locks">
              <div class="fc-tip fc-tip-with-action">
                <span>
                  在「文件管理」中右键文件可添加锁定。此处集中管理当前作用域下已锁定的单文件，可随时切换锁强度或批量解锁。
                </span>
                <UiButton size="sm" @click="goFileBrowse">前往文件管理</UiButton>
              </div>

              <UiToolbar>
                <template #filters>
                  <el-input
                    v-model="lockFilter"
                    class="fc-filter-input"
                    placeholder="在当前列表过滤（路径 / 原因 / 设备）"
                    clearable
                    size="small"
                    style="width: 280px"
                  />
                  <span v-if="lockFilter" class="fc-filter-count">{{ filteredLocks.length }} / {{ visibleLocks.length }}</span>
                </template>
                <template #right>
                  <UiButton size="sm" :loading="loadingLocks" @click="loadLocks">刷新</UiButton>
                  <UiButton
                    variant="danger"
                    size="sm"
                    :disabled="selectedLocks.length === 0"
                    :loading="batchUnlocking"
                    @click="batchUnlockSelected"
                  >
                    批量解锁{{ selectedLocks.length > 0 ? ` (${selectedLocks.length})` : '' }}
                  </UiButton>
                </template>
              </UiToolbar>

              <div v-if="isMobile" v-loading="loadingLocks" class="fc-mobile-list">
                <div v-if="filteredLocks.length > 0" class="fc-mobile-select-bar">
                  <el-checkbox
                    :model-value="allLocksSelected"
                    :indeterminate="selectedLocks.length > 0 && !allLocksSelected"
                    @change="toggleAllLocksSelection"
                  >
                    全选 ({{ filteredLocks.length }})
                  </el-checkbox>
                </div>
                <MobileListCard
                  v-for="row in filteredLocks"
                  :key="row.id"
                  class="stack-actions-card"
                  :selectable="true"
                  :selected="isLockSelected(row)"
                  @update:selected="(val: boolean) => toggleLockSelection(row, val)"
                >
                  <template #title>
                    <code class="fc-code fc-code-wrap">{{ row.path }}</code>
                  </template>
                  <template #meta>
                    <span>设备: {{ deviceName(row.device_id) }}</span>
                    <span v-if="row.reason">原因: {{ row.reason }}</span>
                    <span class="fc-time">{{ formatTime(row.created_at) }}</span>
                    <span v-if="auth.isAdmin && row.created_by">创建者: {{ row.created_by }}</span>
                  </template>
                  <template #extra>
                    <div :class="{ 'fc-seg-busy': lockBusy.isBusy(row.id) }">
                      <UiSegmented
                        size="sm"
                        :model-value="row.level === 'deny_all' ? 'deny_all' : 'readonly'"
                        :options="LOCK_LEVEL_OPTIONS"
                        @update:model-value="(v) => setLockLevel(row, v === 'deny_all' ? 'deny_all' : 'readonly')"
                      />
                    </div>
                  </template>
                  <template #actions>
                    <UiButton
                      variant="text"
                      size="sm"
                      class="btn-danger-text"
                      :loading="lockBusy.isBusy(row.id)"
                      @click="unlockOne(row)"
                    >
                      解锁
                    </UiButton>
                  </template>
                </MobileListCard>
                <UiEmpty v-if="!loadingLocks && filteredLocks.length === 0" description="该作用域暂无单文件锁定" />
              </div>

              <el-table
                v-else
                ref="lockTableRef"
                :data="filteredLocks"
                v-loading="loadingLocks"
                stripe
                @selection-change="onLockSelectionChange"
                @row-contextmenu="onLockContextMenu"
              >
                <el-table-column type="selection" width="44" />
                <el-table-column label="设备" min-width="150" show-overflow-tooltip>
                  <template #default="{ row }">{{ deviceName(row.device_id) }}</template>
                </el-table-column>
                <el-table-column prop="path" label="文件路径" min-width="230" show-overflow-tooltip>
                  <template #default="{ row }">
                    <code class="fc-code">{{ row.path }}</code>
                  </template>
                </el-table-column>
                <el-table-column label="锁强度" width="156">
                  <template #default="{ row }">
                    <div :class="{ 'fc-seg-busy': lockBusy.isBusy(row.id) }">
                      <UiSegmented
                        size="sm"
                        :model-value="row.level === 'deny_all' ? 'deny_all' : 'readonly'"
                        :options="LOCK_LEVEL_OPTIONS"
                        @update:model-value="(v) => setLockLevel(row, v === 'deny_all' ? 'deny_all' : 'readonly')"
                      />
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="reason" label="原因" min-width="110" show-overflow-tooltip>
                  <template #default="{ row }">{{ row.reason || '—' }}</template>
                </el-table-column>
                <el-table-column label="锁定时间" width="164" show-overflow-tooltip>
                  <template #default="{ row }">
                    <span class="fc-time">{{ formatTime(row.created_at) }}</span>
                  </template>
                </el-table-column>
                <el-table-column v-if="auth.isAdmin" prop="created_by" label="创建者" width="100" show-overflow-tooltip />
                <el-table-column label="操作" width="76" align="right">
                  <template #default="{ row }">
                    <UiButton
                      variant="text"
                      size="sm"
                      class="btn-danger-text"
                      :loading="lockBusy.isBusy(row.id)"
                      @click="unlockOne(row)"
                    >
                      解锁
                    </UiButton>
                  </template>
                </el-table-column>
                <template #empty>
                  <UiEmpty description="该作用域暂无单文件锁定" />
                </template>
              </el-table>
            </el-tab-pane>
          </el-tabs>
        </UiCard>
      </div>
    </div>

    <!-- 右键菜单（强制 ContextMenu.vue） -->
    <ContextMenu v-model="ctx.visible" :x="ctx.x" :y="ctx.y" :items="ctxItems" />

    <!-- 单独开关覆盖管理 -->
    <ControlOverridesDialog
      v-model="overridesDialogVisible"
      :rows="overrideDialogRows"
      :busy="overridesResetting"
      @reset-targets="onResetOverrideTargets"
      @reset-all="onResetOverrideAll"
    />

    <!-- 设备最终生效规则预览 -->
    <el-dialog
      v-model="previewDialog.visible"
      title="设备最终生效规则预览"
      width="min(760px, 94vw)"
      destroy-on-close
    >
      <div class="pv-picker">
        <el-select
          v-model="previewDialog.deviceId"
          filterable
          placeholder="选择要预览的设备"
          style="flex: 1"
          @change="loadEffectivePreview"
        >
          <DeviceOptions :devices="devices">
            <template #default="{ device }">
              <el-option :label="deviceDisplayName(device)" :value="device.id" />
            </template>
          </DeviceOptions>
        </el-select>
        <UiButton size="sm" :loading="previewDialog.loading" @click="loadEffectivePreview">刷新</UiButton>
      </div>

      <div v-loading="previewDialog.loading" class="pv-body">
        <template v-if="previewDialog.data">
          <div class="pv-summary">
            <div class="pv-summary-row">
              <UiBadge :tone="previewDialog.data.is_bigscreen ? 'muted' : (previewDialog.data.enabled ? 'ok' : 'bad')">
                {{
                  previewDialog.data.is_bigscreen
                    ? '教室大屏 · 自动豁免通用拦截'
                    : (previewDialog.data.enabled ? '文件拦截：已开启' : '文件拦截：已停用')
                }}
              </UiBadge>
              <UiBadge tone="brand">
                开关来源：{{ enableSourceLabel(previewDialog.data.enable_source) }}
              </UiBadge>
              <span v-if="previewDialog.data.version" class="pv-meta">
                版本：<code>{{ previewDialog.data.version }}</code>
              </span>
            </div>
            <div class="pv-summary-counts">
              生效拦截规则 <strong>{{ previewDialog.data.rules.length }}</strong> 条 ·
              例外目录 <strong>{{ previewDialog.data.exceptions.length }}</strong> 条 ·
              单文件锁定 <strong>{{ previewDialog.data.locks.length }}</strong> 条
            </div>
          </div>

          <el-tabs v-model="previewDialog.tab" class="pv-tabs">
            <el-tab-pane :label="`拦截规则 (${previewDialog.data.rules.length})`" name="rules">
              <el-table :data="previewDialog.data.rules" size="small" max-height="320" stripe>
                <el-table-column label="来源层" width="130" show-overflow-tooltip>
                  <template #default="{ row }">
                    <UiBadge :tone="layerBadgeTone(row.layer)">
                      {{ sourceLayerText(row.layer, row.target_id) }}
                    </UiBadge>
                  </template>
                </el-table-column>
                <el-table-column label="类型" width="84">
                  <template #default="{ row }">
                    <UiBadge :tone="row.rule_type === 'ext' ? 'warn' : 'brand'">
                      {{ row.rule_type === 'ext' ? '扩展名' : '关键词' }}
                    </UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="pattern" label="模式" min-width="160" show-overflow-tooltip>
                  <template #default="{ row }">
                    <code class="fc-code">{{ row.pattern }}</code>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip>
                  <template #default="{ row }">{{ row.note || '—' }}</template>
                </el-table-column>
                <template #empty>
                  <UiEmpty description="该设备暂无生效的拦截规则" />
                </template>
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`例外目录 (${previewDialog.data.exceptions.length})`" name="exceptions">
              <el-table :data="previewDialog.data.exceptions" size="small" max-height="320" stripe>
                <el-table-column label="来源层" width="130" show-overflow-tooltip>
                  <template #default="{ row }">
                    <UiBadge :tone="layerBadgeTone(row.layer)">
                      {{ sourceLayerText(row.layer, row.target_id) }}
                    </UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="dir_path" label="目录路径" min-width="240" show-overflow-tooltip>
                  <template #default="{ row }">
                    <code class="fc-code">{{ row.dir_path }}</code>
                  </template>
                </el-table-column>
                <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip>
                  <template #default="{ row }">{{ row.note || '—' }}</template>
                </el-table-column>
                <template #empty>
                  <UiEmpty description="该设备暂无生效的例外目录" />
                </template>
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`单文件锁定 (${previewDialog.data.locks.length})`" name="locks">
              <el-table :data="previewDialog.data.locks" size="small" max-height="320" stripe>
                <el-table-column prop="path" label="文件路径" min-width="240" show-overflow-tooltip>
                  <template #default="{ row }">
                    <code class="fc-code">{{ row.path }}</code>
                  </template>
                </el-table-column>
                <el-table-column label="锁强度" width="100">
                  <template #default="{ row }">
                    <UiBadge :tone="row.level === 'deny_all' ? 'bad' : 'warn'">
                      {{ row.level === 'deny_all' ? '完全禁止' : '只读' }}
                    </UiBadge>
                  </template>
                </el-table-column>
                <el-table-column prop="reason" label="原因" min-width="120" show-overflow-tooltip>
                  <template #default="{ row }">{{ row.reason || '—' }}</template>
                </el-table-column>
                <el-table-column label="锁定时间" width="154" show-overflow-tooltip>
                  <template #default="{ row }">
                    <span class="fc-time">{{ formatTime(row.created_at) }}</span>
                  </template>
                </el-table-column>
                <template #empty>
                  <UiEmpty description="该设备暂无单文件锁定" />
                </template>
              </el-table>
            </el-tab-pane>
          </el-tabs>
        </template>
        <UiEmpty v-else-if="!previewDialog.loading" description="请选择设备以查看最终生效配置" />
      </div>

      <template #footer>
        <el-button @click="previewDialog.visible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 编辑拦截规则 -->
    <el-dialog v-model="editRuleDialog.visible" title="编辑拦截规则" width="min(440px, 94vw)">
      <el-form :label-width="isMobile ? undefined : '80px'" :label-position="isMobile ? 'top' : 'right'">
        <el-form-item label="类型">
          <UiBadge :tone="editRuleDialog.rule_type === 'ext' ? 'warn' : 'brand'">
            {{ editRuleDialog.rule_type === 'ext' ? '扩展名' : '文件名关键词（至少 2 个字符）' }}
          </UiBadge>
        </el-form-item>
        <el-form-item label="模式">
          <el-input
            v-model="editRuleDialog.pattern"
            :placeholder="editRuleDialog.rule_type === 'ext' ? '扩展名，不含点号' : '文件名关键词，至少 2 个字符'"
            clearable
            @keyup.enter="saveEditRule"
          />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="editRuleDialog.note" clearable placeholder="选填" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editRuleDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="editRuleDialog.saving" @click="saveEditRule">保存</el-button>
      </template>
    </el-dialog>

    <!-- 编辑例外目录 -->
    <el-dialog v-model="editExcDialog.visible" title="编辑例外目录" width="min(440px, 94vw)">
      <el-form :label-width="isMobile ? undefined : '80px'" :label-position="isMobile ? 'top' : 'right'">
        <el-form-item label="目录">
          <el-input
            v-model="editExcDialog.dir_path"
            placeholder="如 C:\ClassFiles、~desktop\作业"
            clearable
            @keyup.enter="saveEditExc"
          />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="editExcDialog.note" clearable placeholder="选填" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editExcDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="editExcDialog.saving" @click="saveEditExc">保存</el-button>
      </template>
    </el-dialog>

    <DuplicateRuleDialog
      v-model="dup.visible"
      :detail="dup.detail"
      :kind-label="kindLabel"
      :scope-label="scopeLabelOf"
      @locate="locateRule"
      @force="onDupForce"
      @enable="onDupEnable"
    />
  </ControlPageShell>
</template>

<script setup lang="ts">
defineOptions({ name: 'FileControl' })
import { ref, reactive, computed, onMounted, onActivated } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import ControlPageShell from '@/components/control/ControlPageShell.vue'
import ControlScopeSidebar, {
  type ControlLayer,
  type ScopeBadge,
  type ScopeDeviceItem,
} from '@/components/control/ControlScopeSidebar.vue'
import ControlOverrideBar, { type ControlSwitchItem } from '@/components/control/ControlOverrideBar.vue'
import ControlOverridesDialog, { type OverrideRow } from '@/components/control/ControlOverridesDialog.vue'
import { UiCard, UiButton, UiSegmented, UiBadge, UiToolbar, UiEmpty } from '@/components/ui'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import DuplicateRuleDialog from '@/components/common/DuplicateRuleDialog.vue'
import RuleGlobalSearch, { type RuleSearchEntry } from '@/components/common/RuleGlobalSearch.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useIsMobile } from '@/utils/responsive'
import { useBusyIds } from '@/composables/useBusyIds'
import { useRowFlash } from '@/composables/useRowFlash'
import { createLatestRequest } from '@/utils/latestRequest'
import { extractDupDetail, type DuplicateDetail, type DuplicateEntry } from '@/utils/ruleDedup'
import { extractApiErrorMessage } from '@/api/error'
import { useAuthStore } from '@/stores/auth'
import { getGroups, type GroupItem } from '@/api/groups'
import { getDevices, deviceDisplayName, type Device } from '@/api/devices'
import {
  listInterceptRules,
  createInterceptRule,
  updateInterceptRule,
  deleteInterceptRule,
  listInterceptExceptions,
  createInterceptException,
  updateInterceptException,
  deleteInterceptException,
  listFileLocks,
  lockFiles,
  unlockFiles,
  getFileControlEnableOverrides,
  setFileControlEnableOverride,
  resetFileControlEnableOverrides,
  getFileControlEffective,
  syncFileControlNow,
  type InterceptRule,
  type InterceptException,
  type InterceptLayer,
  type FileLock,
  type FileControlEnableOverrideRow,
  type FileControlEffectivePreview,
} from '@/api/filemanager'

const RULE_EXPLAIN =
  '开关按「单台设备 > 所属分组 > 全部设备」就近生效；拦截规则逐层叠加，例外目录对所有层级的拦截规则均生效（白名单优先）。修改后立即保存并通知在线设备自动同步，离线设备上线后自动拉取。'

const LOCK_LEVEL_OPTIONS = [
  { label: '只读', value: 'readonly' },
  { label: '完全禁止', value: 'deny_all' },
]

const router = useRouter()
const auth = useAuthStore()
const isMobile = useIsMobile(960)
const scopeDrawerOpen = ref(false)

const activeTab = ref<'rules' | 'exceptions' | 'locks'>('rules')
const groups = ref<GroupItem[]>([])
const devices = ref<Device[]>([])
const ruleCounts = ref<Record<string, number>>({})

const groupMap = computed(() => {
  const m = new Map<number, GroupItem>()
  for (const g of groups.value) m.set(g.id, g)
  return m
})

const deviceMap = computed(() => {
  const m = new Map<string, Device>()
  for (const d of devices.value) m.set(d.id, d)
  return m
})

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

// ===== 作用域 =====
const scope = reactive<{ layer: ControlLayer; targetId: string; label: string }>({
  layer: 'global',
  targetId: '',
  label: '全部设备（默认）',
})

const canEdit = computed(() => auth.isAdmin || scope.layer !== 'global')

const selectedDevice = computed<Device | null>(() =>
  scope.layer === 'device' ? deviceMap.value.get(scope.targetId) || null : null,
)

const isSelectedBigscreen = computed(() => Boolean(selectedDevice.value?.is_bigscreen))

function onScopeSelect(payload: { layer: ControlLayer; targetId: string; label: string }) {
  selectScope(payload.layer, payload.targetId, payload.label)
}

function onMobileScopeSelect(payload: { layer: ControlLayer; targetId: string; label: string }) {
  onScopeSelect(payload)
  scopeDrawerOpen.value = false
}

function onMobileManageOverrides() {
  scopeDrawerOpen.value = false
  overridesDialogVisible.value = true
}

function selectScope(layer: InterceptLayer, targetId: string, label: string) {
  scope.layer = layer
  scope.targetId = targetId
  scope.label = label
  selectedLocks.value = []
  loadRules()
  loadExceptions()
  loadLocks()
}

// ===== 三层启停覆盖 =====
const enableInfo = reactive<{
  global: boolean
  overrides: FileControlEnableOverrideRow[]
  effective_by_device: Record<string, { enabled: boolean; source: 'global' | 'group' | 'device' }>
}>({
  global: true,
  overrides: [],
  effective_by_device: {},
})

const switchSaving = ref(false)
const syncingNow = ref(false)
const overridesDialogVisible = ref(false)
const overridesResetting = ref(false)
const overridesGuard = createLatestRequest()

async function loadEnableOverrides(): Promise<void> {
  const token = overridesGuard.next()
  try {
    const res = await getFileControlEnableOverrides()
    if (!overridesGuard.isCurrent(token)) return
    enableInfo.global = Boolean(res.global)
    enableInfo.overrides = res.overrides || []
    enableInfo.effective_by_device = res.effective_by_device || {}
  } catch {
    /* keep previous state if request fails */
  }
}

const scopedOverrides = computed<FileControlEnableOverrideRow[]>(() => {
  if (auth.isAdmin) return enableInfo.overrides
  const allowedGroups = new Set(groups.value.map((g) => String(g.id)))
  const allowedDevices = new Set(devices.value.map((d) => d.id))
  return enableInfo.overrides.filter((o) =>
    o.layer === 'group' ? allowedGroups.has(o.target_id) : allowedDevices.has(o.target_id),
  )
})

const globalSidebarBadge = computed<ScopeBadge>(() => ({
  text: enableInfo.global ? '已开启' : '已停用',
  tone: enableInfo.global ? 'ok' : 'muted',
}))

const sidebarBadges = computed<Record<string, ScopeBadge>>(() => {
  const map: Record<string, ScopeBadge> = {}
  for (const o of scopedOverrides.value) {
    map[`${o.layer}:${o.target_id}`] = {
      text: o.enabled ? '单独开启' : '单独停用',
      tone: o.enabled ? 'ok' : 'bad',
    }
  }
  return map
})

const parentLabel = computed(() => {
  if (scope.layer === 'group') return '默认'
  if (scope.layer === 'device') {
    return selectedDevice.value?.group_id != null ? '所属分组' : '默认'
  }
  return '上级'
})

const inheritancePath = computed(() => {
  if (scope.layer === 'global') return ''
  if (scope.layer === 'group') return `全部设备（默认） → ${scope.label}`
  const dev = selectedDevice.value
  if (dev?.group_id != null) {
    const gname = dev.group_name || groupMap.value.get(dev.group_id)?.name || `分组 ${dev.group_id}`
    return `全部设备（默认） → ${gname} → ${scope.label}`
  }
  return `全部设备（默认） → ${scope.label}`
})

const currentSwitchState = computed<{
  effectiveValue: boolean
  effectiveSource: 'global' | 'group' | 'device' | 'bigscreen'
  overrideValue: boolean | null
}>(() => {
  if (scope.layer === 'global') {
    return {
      effectiveValue: enableInfo.global,
      effectiveSource: 'global',
      overrideValue: enableInfo.global,
    }
  }
  if (scope.layer === 'group') {
    const ov = enableInfo.overrides.find((o) => o.layer === 'group' && o.target_id === scope.targetId)
    return {
      effectiveValue: ov ? Boolean(ov.enabled) : enableInfo.global,
      effectiveSource: ov ? 'group' : 'global',
      overrideValue: ov ? Boolean(ov.enabled) : null,
    }
  }
  if (isSelectedBigscreen.value) {
    return {
      effectiveValue: false,
      effectiveSource: 'bigscreen',
      overrideValue: null,
    }
  }
  const devOv = enableInfo.overrides.find((o) => o.layer === 'device' && o.target_id === scope.targetId)
  const eff = enableInfo.effective_by_device[scope.targetId]
  if (eff) {
    return {
      effectiveValue: Boolean(eff.enabled),
      effectiveSource: eff.source,
      overrideValue: devOv ? Boolean(devOv.enabled) : null,
    }
  }
  if (devOv) {
    return {
      effectiveValue: Boolean(devOv.enabled),
      effectiveSource: 'device',
      overrideValue: Boolean(devOv.enabled),
    }
  }
  const gid = selectedDevice.value?.group_id
  if (gid != null) {
    const grpOv = enableInfo.overrides.find((o) => o.layer === 'group' && o.target_id === String(gid))
    if (grpOv) {
      return {
        effectiveValue: Boolean(grpOv.enabled),
        effectiveSource: 'group',
        overrideValue: null,
      }
    }
  }
  return {
    effectiveValue: enableInfo.global,
    effectiveSource: 'global',
    overrideValue: null,
  }
})

const overrideSwitches = computed<ControlSwitchItem[]>(() => [
  {
    key: 'enabled',
    label: '文件拦截开关',
    effectiveValue: currentSwitchState.value.effectiveValue,
    effectiveSource: currentSwitchState.value.effectiveSource,
    overrideValue: currentSwitchState.value.overrideValue,
    disabled: switchSaving.value,
  },
])

const summaryLine = computed(() => {
  if (scope.layer === 'global') {
    return '控制所有未单独设置的设备的文件拦截启停，不会覆盖分组或设备的单独设置'
  }
  const st = currentSwitchState.value
  if (scope.layer === 'group') {
    if (st.overrideValue !== null) {
      return `本分组已单独${st.overrideValue ? '开启' : '停用'}文件拦截；组内未单独设置的设备将跟随本分组`
    }
    return `本分组跟随全部设备默认设置（当前${st.effectiveValue ? '已开启' : '已停用'}），可按需单独开启或停用`
  }
  if (isSelectedBigscreen.value) {
    return '教室大屏设备自动豁免全部设备与分组级别的文件拦截'
  }
  if (st.overrideValue !== null) {
    return `本机已单独${st.overrideValue ? '开启' : '停用'}文件拦截，不受分组或全局总开关变化影响`
  }
  if (selectedDevice.value?.group_id != null) {
    const gname =
      selectedDevice.value.group_name ||
      groupMap.value.get(selectedDevice.value.group_id)?.name ||
      `分组 ${selectedDevice.value.group_id}`
    return `本机跟随所属分组「${gname}」（当前${st.effectiveValue ? '已开启' : '已停用'}），可按需单独覆盖`
  }
  return `本机未分配分组，跟随全部设备默认设置（当前${st.effectiveValue ? '已开启' : '已停用'}）`
})

async function onSwitchChange(payload: { key: string; value: boolean | null }) {
  if (payload.key !== 'enabled' || switchSaving.value) return
  if (!canEdit.value) {
    ElMessage.warning('全局层开关仅管理员可修改')
    return
  }
  switchSaving.value = true
  try {
    await setFileControlEnableOverride({
      layer: scope.layer,
      target_id: scope.targetId,
      enabled: payload.value,
    })
    await loadEnableOverrides()
    ElMessage.success('已保存，正在通知在线设备同步')
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '保存开关设置失败'))
  } finally {
    switchSaving.value = false
  }
}

const overrideDialogRows = computed<OverrideRow[]>(() =>
  scopedOverrides.value.map((o) => {
    const dev = o.layer === 'device' ? deviceMap.value.get(o.target_id) : undefined
    const grp = o.layer === 'group' ? groupMap.value.get(Number(o.target_id)) : undefined
    let sub = ''
    if (o.layer === 'device' && dev) {
      const parts: string[] = []
      const gname = dev.group_name || (dev.group_id != null ? groupMap.value.get(dev.group_id)?.name : '')
      if (gname) parts.push(gname)
      if (dev.ip) parts.push(dev.ip)
      sub = parts.join(' · ')
    } else if (o.layer === 'group' && grp) {
      sub = `${grp.device_count} 台设备`
    }
    return {
      layer: o.layer,
      target_id: o.target_id,
      name: scopeName(o.layer, o.target_id),
      sub,
      stateText: o.enabled ? '单独开启' : '单独停用',
      tone: o.enabled ? 'ok' : 'bad',
      updated_at: o.updated_at,
    }
  }),
)

async function onResetOverrideTargets(targets: Array<{ layer: 'group' | 'device'; target_id: string }>) {
  if (!targets.length || overridesResetting.value) return
  overridesResetting.value = true
  try {
    await resetFileControlEnableOverrides({ targets })
    await loadEnableOverrides()
    ElMessage.success('已恢复继承，正在通知在线设备同步')
    if (scopedOverrides.value.length === 0) overridesDialogVisible.value = false
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '恢复继承失败'))
  } finally {
    overridesResetting.value = false
  }
}

async function onResetOverrideAll(resetScope: 'all' | 'groups' | 'devices') {
  if (overridesResetting.value) return
  overridesResetting.value = true
  try {
    if (auth.isAdmin) {
      await resetFileControlEnableOverrides({ scope: resetScope })
    } else {
      const targets = scopedOverrides.value
        .filter((o) => resetScope === 'all' || (resetScope === 'groups' ? o.layer === 'group' : o.layer === 'device'))
        .map((o) => ({ layer: o.layer, target_id: o.target_id }))
      if (targets.length > 0) {
        await resetFileControlEnableOverrides({ targets })
      }
    }
    await loadEnableOverrides()
    ElMessage.success('已恢复继承，正在通知在线设备同步')
    if (scopedOverrides.value.length === 0) overridesDialogVisible.value = false
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '全部恢复继承失败'))
  } finally {
    overridesResetting.value = false
  }
}

async function handleSyncNow() {
  if (syncingNow.value) return
  syncingNow.value = true
  try {
    const payload: { device_ids?: string[]; group_ids?: number[] } = {}
    if (scope.layer === 'device' && scope.targetId) {
      payload.device_ids = [scope.targetId]
    } else if (scope.layer === 'group' && scope.targetId) {
      payload.group_ids = [Number(scope.targetId)]
    }
    await syncFileControlNow(payload)
    ElMessage.success('已通知在线设备同步（离线设备上线后自动拉取）')
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '通知同步失败'))
  } finally {
    syncingNow.value = false
  }
}

// ===== 设备最终生效规则预览 =====
const previewDialog = reactive<{
  visible: boolean
  loading: boolean
  deviceId: string
  tab: 'rules' | 'exceptions' | 'locks'
  data: FileControlEffectivePreview | null
}>({
  visible: false,
  loading: false,
  deviceId: '',
  tab: 'rules',
  data: null,
})
const previewGuard = createLatestRequest()

function pickDefaultPreviewDeviceId(): string {
  if (scope.layer === 'device' && scope.targetId) return scope.targetId
  if (scope.layer === 'group' && scope.targetId) {
    const gid = Number(scope.targetId)
    const inGroup = devices.value.filter((d) => d.group_id === gid)
    const picked =
      inGroup.find((d) => !d.is_bigscreen && d.online) ||
      inGroup.find((d) => !d.is_bigscreen) ||
      inGroup[0]
    if (picked) return picked.id
  }
  const fallback =
    devices.value.find((d) => !d.is_bigscreen && d.online) ||
    devices.value.find((d) => !d.is_bigscreen) ||
    devices.value[0]
  return fallback?.id || ''
}

function openEffectivePreview() {
  previewDialog.deviceId = pickDefaultPreviewDeviceId()
  previewDialog.tab = 'rules'
  previewDialog.data = null
  previewDialog.visible = true
  if (previewDialog.deviceId) {
    loadEffectivePreview()
  }
}

async function loadEffectivePreview() {
  const did = previewDialog.deviceId
  if (!did) {
    previewDialog.data = null
    return
  }
  const token = previewGuard.next()
  previewDialog.loading = true
  try {
    const res = await getFileControlEffective(did)
    if (!previewGuard.isCurrent(token)) return
    previewDialog.data = res.config || null
  } catch (e: any) {
    if (!previewGuard.isCurrent(token)) return
    previewDialog.data = null
    ElMessage.error(extractApiErrorMessage(e, '加载生效规则失败'))
  } finally {
    if (previewGuard.isCurrent(token)) {
      previewDialog.loading = false
    }
  }
}

function enableSourceLabel(src: FileControlEffectivePreview['enable_source']): string {
  if (src === 'device') return '本机单独设置'
  if (src === 'group') return '所属分组'
  if (src === 'bigscreen') return '大屏豁免'
  return '全部设备（默认）'
}

function layerBadgeTone(layer: InterceptLayer): 'brand' | 'ok' | 'warn' {
  if (layer === 'group') return 'ok'
  if (layer === 'device') return 'warn'
  return 'brand'
}

function sourceLayerText(layer: InterceptLayer, targetId: string): string {
  if (layer === 'global') return '全部设备'
  if (layer === 'group') return `分组 · ${scopeName('group', targetId)}`
  return '本机'
}

// ===== 拦截规则 =====
const rules = ref<InterceptRule[]>([])
const loadingRules = ref(false)
const ruleType = ref<'ext' | 'keyword'>('ext')
const newRulePattern = ref('')
const addingRule = ref(false)
const ruleBusy = useBusyIds()
const ruleTableRef = ref()
const ruleFilter = ref('')

const filteredRules = computed(() => {
  const s = ruleFilter.value.trim().toLowerCase()
  if (!s) return rules.value
  return rules.value.filter(
    (r) =>
      r.pattern.toLowerCase().includes(s) ||
      (r.note || '').toLowerCase().includes(s) ||
      (r.created_by || '').toLowerCase().includes(s),
  )
})

const rulesGuard = createLatestRequest()

async function loadRules(): Promise<boolean> {
  const token = rulesGuard.next()
  loadingRules.value = true
  try {
    const res = await listInterceptRules({ layer: scope.layer, target_id: scope.targetId })
    if (!rulesGuard.isCurrent(token)) return false
    rules.value = res.rules || []
    return true
  } catch {
    return false
  } finally {
    if (rulesGuard.isCurrent(token)) {
      loadingRules.value = false
    }
  }
}

function validateRulePattern(type: 'ext' | 'keyword', raw: string): string | null {
  const trimmed = raw.trim()
  if (!trimmed) {
    ElMessage.warning('内容不能为空')
    return null
  }
  if (type === 'ext') {
    const clean = trimmed.replace(/^\.+/, '').toLowerCase()
    if (!clean || /[/\\\s]/.test(clean)) {
      ElMessage.warning('扩展名不合法（不含点号、斜杠或空格）')
      return null
    }
    return clean
  }
  if (trimmed.length < 2) {
    ElMessage.warning('文件名关键词至少需要 2 个字符')
    return null
  }
  return trimmed
}

async function doAddRule(p: string, force: boolean) {
  await createInterceptRule({
    rule_type: ruleType.value,
    pattern: p,
    layer: scope.layer,
    target_id: scope.targetId,
    force,
  })
  ElMessage.success('已添加并通知在线设备同步')
  newRulePattern.value = ''
  await loadRules()
  refreshRuleCounts()
}

async function addRule() {
  if (!canEdit.value || addingRule.value) return
  const p = validateRulePattern(ruleType.value, newRulePattern.value)
  if (!p) return
  addingRule.value = true
  try {
    await doAddRule(p, false)
  } catch (e: any) {
    if (!onDupCaught(e, () => doAddRule(p, true))) {
      ElMessage.error(extractApiErrorMessage(e, '添加失败'))
    }
  } finally {
    addingRule.value = false
  }
}

async function toggleRule(row: InterceptRule, v: boolean) {
  if (!canEdit.value) return
  await ruleBusy.run(row.id, async () => {
    try {
      await updateInterceptRule(row.id, { enabled: v })
      row.enabled = v ? 1 : 0
      ElMessage.success('已保存，正在通知在线设备同步')
    } catch (e: any) {
      ElMessage.error(extractApiErrorMessage(e, '操作失败'))
    }
  })
}

async function removeRule(row: InterceptRule) {
  if (!canEdit.value) return
  try {
    await ElMessageBox.confirm(`删除规则「${row.pattern}」？命中的文件将自动恢复访问。`, '确认', { type: 'warning' })
  } catch {
    return
  }
  await ruleBusy.run(row.id, async () => {
    try {
      await deleteInterceptRule(row.id)
      ElMessage.success('已删除并通知在线设备同步')
      await loadRules()
      refreshRuleCounts()
    } catch (e: any) {
      ElMessage.error(extractApiErrorMessage(e, '删除失败'))
    }
  })
}

const editRuleDialog = reactive({
  visible: false,
  saving: false,
  id: 0,
  rule_type: 'ext' as 'ext' | 'keyword',
  pattern: '',
  note: '',
})

function openEditRule(row: InterceptRule) {
  if (!canEdit.value) return
  editRuleDialog.id = row.id
  editRuleDialog.rule_type = row.rule_type
  editRuleDialog.pattern = row.pattern
  editRuleDialog.note = row.note || ''
  editRuleDialog.visible = true
}

async function doSaveEditRule(p: string, force: boolean) {
  await updateInterceptRule(editRuleDialog.id, { pattern: p, note: editRuleDialog.note, force })
  ElMessage.success('已保存并通知在线设备同步')
  editRuleDialog.visible = false
  await loadRules()
}

async function saveEditRule() {
  if (!canEdit.value || editRuleDialog.saving) return
  const p = validateRulePattern(editRuleDialog.rule_type, editRuleDialog.pattern)
  if (!p) return
  editRuleDialog.saving = true
  try {
    await doSaveEditRule(p, false)
  } catch (e: any) {
    if (!onDupCaught(e, () => doSaveEditRule(p, true))) {
      ElMessage.error(extractApiErrorMessage(e, '保存失败'))
    }
  } finally {
    editRuleDialog.saving = false
  }
}

// ===== 例外目录 =====
const exceptions = ref<InterceptException[]>([])
const loadingExc = ref(false)
const newExcDirPath = ref('')
const addingExc = ref(false)
const excBusy = useBusyIds()
const excTableRef = ref()
const excFilter = ref('')

const filteredExceptions = computed(() => {
  const s = excFilter.value.trim().toLowerCase()
  if (!s) return exceptions.value
  return exceptions.value.filter(
    (r) =>
      r.dir_path.toLowerCase().includes(s) ||
      (r.note || '').toLowerCase().includes(s) ||
      (r.created_by || '').toLowerCase().includes(s),
  )
})

const excGuard = createLatestRequest()

async function loadExceptions(): Promise<boolean> {
  const token = excGuard.next()
  loadingExc.value = true
  try {
    const res = await listInterceptExceptions({ layer: scope.layer, target_id: scope.targetId })
    if (!excGuard.isCurrent(token)) return false
    exceptions.value = res.exceptions || []
    return true
  } catch {
    return false
  } finally {
    if (excGuard.isCurrent(token)) {
      loadingExc.value = false
    }
  }
}

async function doAddExc(p: string, force: boolean) {
  await createInterceptException({
    dir_path: p,
    layer: scope.layer,
    target_id: scope.targetId,
    force,
  })
  ElMessage.success('已添加并通知在线设备同步')
  newExcDirPath.value = ''
  await loadExceptions()
  refreshRuleCounts()
}

async function addExc() {
  if (!canEdit.value || addingExc.value) return
  const p = newExcDirPath.value.trim()
  if (!p) {
    ElMessage.warning('目录不能为空')
    return
  }
  if (p.length < 3) {
    ElMessage.warning('目录路径至少需要 3 个字符')
    return
  }
  addingExc.value = true
  try {
    await doAddExc(p, false)
  } catch (e: any) {
    if (!onDupCaught(e, () => doAddExc(p, true))) {
      ElMessage.error(extractApiErrorMessage(e, '添加失败'))
    }
  } finally {
    addingExc.value = false
  }
}

async function toggleExc(row: InterceptException, v: boolean) {
  if (!canEdit.value) return
  await excBusy.run(row.id, async () => {
    try {
      await updateInterceptException(row.id, { enabled: v })
      row.enabled = v ? 1 : 0
      ElMessage.success('已保存，正在通知在线设备同步')
    } catch (e: any) {
      ElMessage.error(extractApiErrorMessage(e, '操作失败'))
    }
  })
}

async function removeExc(row: InterceptException) {
  if (!canEdit.value) return
  try {
    await ElMessageBox.confirm(`删除例外目录「${row.dir_path}」？`, '确认', { type: 'warning' })
  } catch {
    return
  }
  await excBusy.run(row.id, async () => {
    try {
      await deleteInterceptException(row.id)
      ElMessage.success('已删除并通知在线设备同步')
      await loadExceptions()
      refreshRuleCounts()
    } catch (e: any) {
      ElMessage.error(extractApiErrorMessage(e, '删除失败'))
    }
  })
}

const editExcDialog = reactive({ visible: false, saving: false, id: 0, dir_path: '', note: '' })

function openEditExc(row: InterceptException) {
  if (!canEdit.value) return
  editExcDialog.id = row.id
  editExcDialog.dir_path = row.dir_path
  editExcDialog.note = row.note || ''
  editExcDialog.visible = true
}

async function doSaveEditExc(p: string, force: boolean) {
  await updateInterceptException(editExcDialog.id, { dir_path: p, note: editExcDialog.note, force })
  ElMessage.success('已保存并通知在线设备同步')
  editExcDialog.visible = false
  await loadExceptions()
}

async function saveEditExc() {
  if (!canEdit.value || editExcDialog.saving) return
  const p = editExcDialog.dir_path.trim()
  if (!p) {
    ElMessage.warning('目录不能为空')
    return
  }
  if (p.length < 3) {
    ElMessage.warning('目录路径至少需要 3 个字符')
    return
  }
  editExcDialog.saving = true
  try {
    await doSaveEditExc(p, false)
  } catch (e: any) {
    if (!onDupCaught(e, () => doSaveEditExc(p, true))) {
      ElMessage.error(extractApiErrorMessage(e, '保存失败'))
    }
  } finally {
    editExcDialog.saving = false
  }
}

// ===== 单文件锁定 =====
const locks = ref<FileLock[]>([])
const loadingLocks = ref(false)
const lockFilter = ref('')
const lockTableRef = ref()
const selectedLocks = ref<FileLock[]>([])
const batchUnlocking = ref(false)
const lockBusy = useBusyIds()
const locksGuard = createLatestRequest()

async function loadLocks() {
  const token = locksGuard.next()
  loadingLocks.value = true
  try {
    if (scope.layer === 'device' && scope.targetId) {
      const res = await listFileLocks({ device_id: scope.targetId })
      if (!locksGuard.isCurrent(token)) return
      locks.value = res.locks || []
    } else {
      const PAGE_SIZE = 1000
      const MAX_PAGES = 10
      const collected: FileLock[] = []
      for (let page = 0; page < MAX_PAGES; page++) {
        const res = await listFileLocks({ limit: PAGE_SIZE, offset: page * PAGE_SIZE })
        if (!locksGuard.isCurrent(token)) return
        const chunk = res.locks || []
        collected.push(...chunk)
        if (chunk.length < PAGE_SIZE) break
      }
      if (!locksGuard.isCurrent(token)) return
      locks.value = collected
    }
    selectedLocks.value = []
  } catch {
    /* keep existing list on transient error */
  } finally {
    if (locksGuard.isCurrent(token)) {
      loadingLocks.value = false
    }
  }
}

const visibleLocks = computed(() => {
  if (scope.layer === 'device') {
    return locks.value.filter((l) => l.device_id === scope.targetId)
  }
  if (scope.layer === 'group') {
    const gid = Number(scope.targetId)
    const ids = new Set(devices.value.filter((d) => d.group_id === gid).map((d) => d.id))
    return locks.value.filter((l) => ids.has(l.device_id))
  }
  if (!auth.isAdmin) {
    const allowedIds = new Set(devices.value.map((d) => d.id))
    return locks.value.filter((l) => allowedIds.has(l.device_id))
  }
  return locks.value
})

function deviceName(id: string): string {
  const d = deviceMap.value.get(id)
  return d ? deviceDisplayName(d) : id
}

const filteredLocks = computed(() => {
  const s = lockFilter.value.trim().toLowerCase()
  if (!s) return visibleLocks.value
  return visibleLocks.value.filter(
    (l) =>
      l.path.toLowerCase().includes(s) ||
      (l.reason || '').toLowerCase().includes(s) ||
      deviceName(l.device_id).toLowerCase().includes(s),
  )
})

function onLockSelectionChange(rows: FileLock[]) {
  selectedLocks.value = rows
}

function isLockSelected(row: FileLock): boolean {
  return selectedLocks.value.some((r) => r.id === row.id)
}

function toggleLockSelection(row: FileLock, checked: boolean) {
  if (checked) {
    if (!isLockSelected(row)) selectedLocks.value = [...selectedLocks.value, row]
  } else {
    selectedLocks.value = selectedLocks.value.filter((r) => r.id !== row.id)
  }
}

const allLocksSelected = computed(
  () => filteredLocks.value.length > 0 && filteredLocks.value.every((r) => isLockSelected(r)),
)

function toggleAllLocksSelection(val: unknown) {
  selectedLocks.value = Boolean(val) ? [...filteredLocks.value] : []
}

function goFileBrowse() {
  router.push('/files/browse')
}

async function setLockLevel(row: FileLock, nextLevel: 'readonly' | 'deny_all') {
  const current: 'readonly' | 'deny_all' = row.level === 'deny_all' ? 'deny_all' : 'readonly'
  if (current === nextLevel || lockBusy.isBusy(row.id)) return
  await lockBusy.run(row.id, async () => {
    try {
      const res: any = await lockFiles({
        device_ids: [row.device_id],
        paths: [row.path],
        level: nextLevel,
        reason: row.reason || '',
      })
      if (res && res.ok === false) {
        throw new Error(res.error || res.detail || '切换锁强度失败')
      }
      row.level = nextLevel
      ElMessage.success(
        `已切换为「${nextLevel === 'deny_all' ? '完全禁止' : '只读'}」，正在通知在线设备同步`,
      )
    } catch (e: any) {
      ElMessage.error(extractApiErrorMessage(e, '切换锁强度失败'))
    }
  })
}

async function unlockOne(row: FileLock) {
  try {
    await ElMessageBox.confirm(`确定解锁「${row.path}」吗？`, '确认解锁', { type: 'warning' })
  } catch {
    return
  }
  await lockBusy.run(row.id, async () => {
    try {
      const res: any = await unlockFiles({ device_ids: [row.device_id], paths: [row.path] })
      if (res && res.ok === false) {
        throw new Error(res.error || res.detail || '解锁失败')
      }
      ElMessage.success('已解锁并通知在线设备同步')
      await loadLocks()
    } catch (e: any) {
      ElMessage.error(extractApiErrorMessage(e, '解锁失败'))
    }
  })
}

async function batchUnlockSelected() {
  const targets = [...selectedLocks.value]
  if (targets.length === 0 || batchUnlocking.value) return
  try {
    await ElMessageBox.confirm(
      `确定批量解锁已选中的 ${targets.length} 条文件锁定记录吗？`,
      '批量解锁确认',
      { type: 'warning', confirmButtonText: '确认解锁', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  batchUnlocking.value = true
  try {
    // 按设备分组调用 unlockFiles，避免跨设备误解锁无关路径
    const byDevice = new Map<string, string[]>()
    for (const item of targets) {
      const list = byDevice.get(item.device_id) || []
      if (!list.includes(item.path)) list.push(item.path)
      byDevice.set(item.device_id, list)
    }
    const settled = await Promise.allSettled(
      Array.from(byDevice.entries()).map(([deviceId, paths]) =>
        unlockFiles({ device_ids: [deviceId], paths }),
      ),
    )
    const failed = settled.filter(
      (r) => r.status === 'rejected' || (r.status === 'fulfilled' && r.value && !r.value.ok),
    ).length
    if (failed === 0) {
      ElMessage.success(`已批量解锁 ${targets.length} 条记录，正在通知在线设备同步`)
    } else if (failed < settled.length) {
      ElMessage.warning(`部分解锁完成（${settled.length - failed}/${settled.length} 台设备成功）`)
    } else {
      ElMessage.error('批量解锁失败')
    }
    await loadLocks()
  } finally {
    batchUnlocking.value = false
  }
}

function formatTime(raw?: string): string {
  if (!raw) return '—'
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw.replace('T', ' ').slice(0, 19)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

// ===== 查重弹窗 + 跳转定位 + 全局搜索 + 侧栏计数 =====
const ruleFlash = useRowFlash(ruleTableRef)
const excFlash = useRowFlash(excTableRef)
const countsGuard = createLatestRequest()

async function refreshRuleCounts() {
  const token = countsGuard.next()
  try {
    const [r, e] = await Promise.all([listInterceptRules(), listInterceptExceptions()])
    if (!countsGuard.isCurrent(token)) return
    const next: Record<string, number> = {}
    for (const item of r.rules || []) {
      if (item.layer === 'group' || item.layer === 'device') {
        const k = `${item.layer}:${item.target_id}`
        next[k] = (next[k] || 0) + 1
      }
    }
    for (const item of e.exceptions || []) {
      if (item.layer === 'group' || item.layer === 'device') {
        const k = `${item.layer}:${item.target_id}`
        next[k] = (next[k] || 0) + 1
      }
    }
    ruleCounts.value = next
  } catch {
    /* non-critical sidebar badge counts */
  }
}

const dup = reactive({
  visible: false,
  detail: null as DuplicateDetail | null,
  retry: null as null | (() => Promise<void>),
})

const KIND_LABELS: Record<string, string> = { rule: '拦截规则', exception: '例外目录' }
function kindLabel(kind: string) {
  return KIND_LABELS[kind] || kind
}

function scopeName(layer: InterceptLayer, tid: string): string {
  if (layer === 'global') return '全部设备（默认）'
  if (layer === 'group') return groupMap.value.get(Number(tid))?.name || `分组 ${tid}`
  const d = deviceMap.value.get(tid)
  return d ? deviceDisplayName(d) : tid
}

function scopeLabelOf(e: { layer: InterceptLayer; target_id: string }): string {
  if (e.layer === 'global') return '全部设备'
  if (e.layer === 'group') return '分组 · ' + scopeName('group', e.target_id)
  return '设备 · ' + scopeName('device', e.target_id)
}

async function locateRule(entry: { kind: string; layer: InterceptLayer; target_id: string; id: number }) {
  dup.visible = false
  scope.layer = entry.layer
  scope.targetId = entry.target_id
  scope.label = scopeName(entry.layer, entry.target_id)
  selectedLocks.value = []
  loadLocks()
  if (entry.kind === 'exception') {
    activeTab.value = 'exceptions'
    excFilter.value = ''
    const [loaded] = await Promise.all([loadExceptions(), loadRules()])
    if (!loaded) return
    if (!exceptions.value.some((r) => r.id === entry.id)) {
      ElMessage.info('规则存在但当前列表不可见（可能由其他教师创建）')
      return
    }
    await excFlash.flash(entry.id)
  } else {
    activeTab.value = 'rules'
    ruleFilter.value = ''
    const [loaded] = await Promise.all([loadRules(), loadExceptions()])
    if (!loaded) return
    if (!rules.value.some((r) => r.id === entry.id)) {
      ElMessage.info('规则存在但当前列表不可见（可能由其他教师创建）')
      return
    }
    await ruleFlash.flash(entry.id)
  }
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
      ElMessage.error(extractApiErrorMessage(e, '操作失败'))
    }
  }
}

async function onDupEnable(e: DuplicateEntry) {
  dup.visible = false
  try {
    if (e.kind === 'exception') await updateInterceptException(e.id, { enabled: true })
    else await updateInterceptRule(e.id, { enabled: true })
    ElMessage.success('已启用已有规则')
    await locateRule(e as any)
  } catch (err: any) {
    ElMessage.error(extractApiErrorMessage(err, '操作失败'))
  }
}

async function fetchAllRules(): Promise<RuleSearchEntry[]> {
  const [r, e] = await Promise.all([listInterceptRules(), listInterceptExceptions()])
  return [
    ...(r.rules || []).map((x) => ({
      id: x.id,
      kind: 'rule',
      kindLabel: x.rule_type === 'ext' ? '扩展名' : '关键词',
      layer: x.layer,
      target_id: x.target_id,
      text: x.pattern,
      enabled: x.enabled,
      note: x.note,
      scopeLabel: scopeLabelOf(x),
    })),
    ...(e.exceptions || []).map((x) => ({
      id: x.id,
      kind: 'exception',
      kindLabel: '例外目录',
      layer: x.layer,
      target_id: x.target_id,
      text: x.dir_path,
      enabled: x.enabled,
      note: x.note,
      scopeLabel: scopeLabelOf(x),
    })),
  ]
}

// ===== 右键菜单（ContextMenu.vue） =====
const ctx = reactive({
  visible: false,
  x: 0,
  y: 0,
  kind: '' as 'rule' | 'exc' | 'lock' | '',
  row: null as any,
})

const ctxItems = computed<ContextMenuItem[]>(() => {
  if (ctx.kind === 'rule') {
    const row = ctx.row as InterceptRule | null
    if (!row || !canEdit.value) return []
    return [
      { label: '编辑', action: () => openEditRule(row) },
      { label: row.enabled ? '禁用' : '启用', action: () => toggleRule(row, !row.enabled) },
      { separator: true },
      { label: '删除', danger: true, action: () => removeRule(row) },
    ]
  }
  if (ctx.kind === 'exc') {
    const row = ctx.row as InterceptException | null
    if (!row || !canEdit.value) return []
    return [
      { label: '编辑', action: () => openEditExc(row) },
      { label: row.enabled ? '禁用' : '启用', action: () => toggleExc(row, !row.enabled) },
      { separator: true },
      { label: '删除', danger: true, action: () => removeExc(row) },
    ]
  }
  if (ctx.kind === 'lock') {
    const row = ctx.row as FileLock | null
    if (!row) return []
    const isDenyAll = row.level === 'deny_all'
    const busy = lockBusy.isBusy(row.id)
    return [
      {
        label: isDenyAll ? '切换为「只读」' : '切换为「完全禁止」',
        disabled: busy,
        action: () => setLockLevel(row, isDenyAll ? 'readonly' : 'deny_all'),
      },
      { separator: true },
      {
        label: '解锁文件',
        danger: true,
        disabled: busy,
        action: () => unlockOne(row),
      },
    ]
  }
  return []
})

function onRuleContextMenu(row: InterceptRule, _col: any, e: MouseEvent) {
  if (!canEdit.value) return
  e.preventDefault()
  ctx.x = e.clientX
  ctx.y = e.clientY
  ctx.kind = 'rule'
  ctx.row = row
  ctx.visible = true
}

function onExcContextMenu(row: InterceptException, _col: any, e: MouseEvent) {
  if (!canEdit.value) return
  e.preventDefault()
  ctx.x = e.clientX
  ctx.y = e.clientY
  ctx.kind = 'exc'
  ctx.row = row
  ctx.visible = true
}

function onLockContextMenu(row: FileLock, _col: any, e: MouseEvent) {
  e.preventDefault()
  ctx.x = e.clientX
  ctx.y = e.clientY
  ctx.kind = 'lock'
  ctx.row = row
  ctx.visible = true
}

// ===== 生命周期 =====
let hasMounted = false

async function loadDevicesAndGroups() {
  try {
    const [g, d] = await Promise.all([getGroups(), getDevices()])
    groups.value = g.groups || []
    devices.value = d.devices || []
  } catch {
    /* ignored */
  }
}

function selectDefaultScopeForRole() {
  if (!auth.isAdmin) {
    if (groups.value.length > 0) {
      const first = groups.value[0]
      scope.layer = 'group'
      scope.targetId = String(first.id)
      scope.label = first.name
      return
    }
    const firstDev = devices.value.find((d) => !d.is_bigscreen) || devices.value[0]
    if (firstDev) {
      scope.layer = 'device'
      scope.targetId = firstDev.id
      scope.label = deviceDisplayName(firstDev)
      return
    }
  }
  scope.layer = 'global'
  scope.targetId = ''
  scope.label = '全部设备（默认）'
}

function reconcileSelectedScope() {
  if (scope.layer === 'group') {
    const found = groupMap.value.get(Number(scope.targetId))
    if (found) scope.label = found.name
    else selectDefaultScopeForRole()
  } else if (scope.layer === 'device') {
    const found = deviceMap.value.get(scope.targetId)
    if (found) scope.label = deviceDisplayName(found)
    else selectDefaultScopeForRole()
  }
}

async function loadAllScopeData() {
  await Promise.all([loadEnableOverrides(), loadRules(), loadExceptions(), loadLocks()])
  refreshRuleCounts()
}

onMounted(async () => {
  await loadDevicesAndGroups()
  selectDefaultScopeForRole()
  await loadAllScopeData()
  hasMounted = true
})

onActivated(async () => {
  if (!hasMounted) return
  await loadDevicesAndGroups()
  reconcileSelectedScope()
  await loadAllScopeData()
})
</script>

<style scoped lang="scss">
.fc-layout {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}

.fc-main {
  flex: 1;
  min-width: 0;
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.fc-card {
  width: 100%;
}

.fc-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  width: 100%;
}

.fc-card-head-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.fc-card-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--ink-900);
}

.fc-tabs {
  :deep(.el-tabs__header) {
    margin-bottom: 12px;
  }
  :deep(.el-tabs__item) {
    font-size: 13.5px;
    font-weight: 500;
  }
}

.fc-tip {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 9px 12px;
  margin-bottom: 12px;
  font-size: 12.5px;
  color: var(--ink-600);
  line-height: 1.55;

  code {
    font-family: Consolas, 'SFMono-Regular', monospace;
    font-size: 12px;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--surface);
    border: 1px solid var(--line);
    color: var(--ink-900);
  }
}

.fc-tip-with-action {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.fc-pattern-input {
  flex: 1;
  min-width: 240px;
}

.fc-filter-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.fc-filter-count {
  font-size: 12px;
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
}

.fc-code {
  font-family: Consolas, 'SFMono-Regular', monospace;
  font-size: 12.5px;
  color: var(--ink-900);
}

.fc-time {
  font-size: 12px;
  color: var(--ink-500);
  font-variant-numeric: tabular-nums;
}

.fc-seg-busy {
  opacity: 0.55;
  pointer-events: none;
}

.btn-danger-text {
  color: var(--bad) !important;
}

/* 生效预览弹窗 */
.pv-picker {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.pv-body {
  min-height: 180px;
}

.pv-summary {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pv-summary-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.pv-meta {
  font-size: 12px;
  color: var(--ink-500);

  code {
    font-family: Consolas, 'SFMono-Regular', monospace;
    color: var(--ink-900);
  }
}

.pv-summary-counts {
  font-size: 12.5px;
  color: var(--ink-600);
  font-variant-numeric: tabular-nums;
}

.pv-tabs {
  :deep(.el-tabs__header) {
    margin-bottom: 10px;
  }
}

.fc-mobile-scope-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
}

.fc-mobile-scope-info {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.fc-mobile-scope-k {
  font-size: 12px;
  color: var(--ink-500);
  flex-shrink: 0;
}

.fc-mobile-scope-v {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fc-mobile-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.fc-mobile-select-bar {
  display: flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line);
}

.fc-mobile-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.fc-code-wrap {
  word-break: break-all;
  white-space: normal;
}

.stack-actions-card {
  flex-wrap: wrap;

  :deep(.mobile-card-title) {
    white-space: normal;
    word-break: break-word;
  }

  :deep(.mobile-card-actions) {
    width: 100%;
    padding-top: 8px;
    margin-top: 4px;
    border-top: 1px solid var(--line-soft);
    justify-content: flex-end;
    gap: 8px;
  }
}

@media (max-width: 960px) {
  .fc-layout {
    flex-direction: column;
  }

  .fc-filter-row {
    flex-wrap: wrap;
  }

  .fc-filter-input,
  .fc-type-select {
    width: 100% !important;
  }

  .fc-pattern-input {
    min-width: 0;
    width: 100%;
  }
}
</style>
