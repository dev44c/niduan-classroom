<template>
  <el-drawer
    v-model="store.progressDrawerVisible"
    direction="rtl"
    :size="isMobile ? '100%' : '420px'"
    :with-header="false"
    :append-to-body="true"
    :modal="true"
    modal-class="progress-drawer-overlay"
    class="global-progress-drawer"
  >
    <div class="drawer-inner">
      <!-- 顶部标题栏 -->
      <div class="drawer-header">
        <div class="header-left">
          <span class="header-title">任务进度</span>
          <span v-if="totalTaskCount > 0" class="header-count">{{ totalTaskCount }}</span>
        </div>
        <div class="header-actions">
          <el-button
            v-if="hasAnyRunning"
            text
            size="small"
            :icon="VideoPause"
            :loading="pausingAll"
            @click="pauseOrResumeAll(true)"
          >暂停</el-button>
          <el-button
            v-if="hasAnyPaused"
            text
            size="small"
            type="primary"
            :icon="VideoPlay"
            :loading="resumingAll"
            @click="pauseOrResumeAll(false)"
          >继续</el-button>
          <el-button
            v-if="hasAnySettled"
            text
            size="small"
            :icon="Delete"
            @click="store.dismissSettledTasks()"
            title="清理所有已结束的任务"
          >清理已完成</el-button>
          <el-button text :icon="Close" size="small" @click="store.progressDrawerVisible = false" />
        </div>
      </div>

      <!-- 总览进度 + 筛选/视图切换（仅存在任务时显示） -->
      <div v-if="totalTaskCount > 0" class="drawer-overview">
        <div class="overview-top">
          <span class="overview-summary">{{ overviewSummaryText }}</span>
          <span class="overview-pct">{{ overallIndeterminate ? '处理中' : `${overallProgress}%` }}</span>
        </div>
        <UiProgressBar
          :value="overallProgress"
          :indeterminate="overallIndeterminate"
          :tone="overallTone"
          :stroke-width="6"
          aria-label="总任务进度"
        />
        <div v-if="tasks.length > 0" class="overview-toolbar">
          <div class="filter-pills" role="tablist" aria-label="按状态筛选任务">
            <button
              type="button"
              class="filter-pill"
              :class="{ active: statusFilter === 'all' }"
              @click="statusFilter = 'all'"
            >
              全部 <span class="pill-num">{{ tasks.length }}</span>
            </button>
            <button
              type="button"
              class="filter-pill"
              :class="{ active: statusFilter === 'active' }"
              @click="statusFilter = 'active'"
            >
              进行中 <span class="pill-num">{{ activeTaskCount }}</span>
            </button>
            <button
              v-if="failedTaskCount > 0 || statusFilter === 'error'"
              type="button"
              class="filter-pill is-danger"
              :class="{ active: statusFilter === 'error' }"
              @click="statusFilter = 'error'"
            >
              异常 <span class="pill-num">{{ failedTaskCount }}</span>
            </button>
          </div>
          <div v-if="tasks.length > 1" class="view-switch" role="tablist" aria-label="切换视图">
            <button
              type="button"
              class="view-tab"
              :class="{ active: viewMode === 'file' }"
              @click="viewMode = 'file'"
            >按文件</button>
            <button
              type="button"
              class="view-tab"
              :class="{ active: viewMode === 'device' }"
              @click="viewMode = 'device'"
            >按设备</button>
          </div>
        </div>
      </div>

      <!-- 任务主体 -->
      <div v-if="totalTaskCount > 0" class="task-list">
        <!-- ── 文件下发：按文件视图（多文件自动按批次分组 + 默认折叠，一目了然） ── -->
        <template v-if="tasks.length > 0 && viewMode === 'file'">
          <div v-if="displayGroups.length === 0" class="filter-empty">
            当前筛选条件下无匹配的下发任务
          </div>

          <template v-for="group in displayGroups" :key="group.key">
            <!-- 多文件批次卡片 -->
            <div v-if="group.isBatch" class="batch-card">
              <div class="batch-header" @click="toggleBatchCollapse(group.key)">
                <div class="batch-header-top">
                  <el-icon
                    class="chevron-icon"
                    :class="{ expanded: !collapsedBatchKeys.has(group.key) }"
                    :size="12"
                  ><ArrowRight /></el-icon>
                  <UiSpinner v-if="group.hasActive" :size="14" color="var(--brand)" />
                  <el-icon v-else-if="group.failCount > 0 && group.okCount === 0" color="var(--bad)" :size="15"><CircleClose /></el-icon>
                  <el-icon v-else-if="group.failCount > 0" color="var(--warn)" :size="15"><WarningFilled /></el-icon>
                  <el-icon v-else-if="group.pausedCount > 0" color="var(--warn)" :size="15"><VideoPause /></el-icon>
                  <el-icon v-else color="var(--good)" :size="15"><CircleCheck /></el-icon>

                  <span class="batch-title">批量下发 · {{ group.tasks.length }} 个文件</span>
                  <span class="batch-sub">{{ group.deviceCount }} 台设备</span>
                  <span class="flex-spacer" />

                  <div class="card-actions" @click.stop>
                    <el-button
                      v-if="group.hasRunning"
                      text
                      size="small"
                      class="icon-action-btn"
                      :icon="VideoPause"
                      :loading="pausingBatchKeys.has(group.key)"
                      @click="pauseOrResumeBatch(group, true)"
                      title="暂停该批次全部文件"
                    />
                    <el-button
                      v-if="group.pausedCount > 0"
                      text
                      type="primary"
                      size="small"
                      class="icon-action-btn"
                      :icon="VideoPlay"
                      :loading="resumingBatchKeys.has(group.key)"
                      @click="pauseOrResumeBatch(group, false)"
                      title="继续该批次全部文件"
                    />
                    <el-button
                      v-if="group.hasCancellable"
                      text
                      type="danger"
                      size="small"
                      class="compact-text-btn"
                      :loading="cancelingBatchKeys.has(group.key)"
                      @click="confirmCancelBatch(group)"
                    >取消批次</el-button>
                    <el-button
                      v-else
                      text
                      size="small"
                      class="icon-action-btn"
                      :icon="Close"
                      @click="dismissBatch(group)"
                      title="移除整个批次"
                    />
                  </div>
                </div>

                <UiProgressBar
                  :value="group.progress"
                  :indeterminate="group.indeterminate"
                  :tone="group.tone"
                  size="sm"
                  class="batch-progress"
                />

                <div class="batch-meta-row">
                  <span class="meta-counts">
                    <span>{{ group.okCount }}/{{ group.totalItems }} 完成</span>
                    <span v-if="group.failCount > 0" class="meta-bad">{{ group.failCount }} 失败</span>
                    <span v-if="group.pausedCount > 0" class="meta-warn">{{ group.pausedCount }} 暂停</span>
                    <span v-if="group.cancelledCount > 0" class="meta-muted">{{ group.cancelledCount }} 取消</span>
                  </span>
                  <button
                    v-if="!collapsedBatchKeys.has(group.key)"
                    type="button"
                    class="inline-link-btn"
                    @click.stop="toggleAllFilesInGroup(group)"
                  >
                    {{ isGroupAllExpanded(group) ? '收起详情' : '展开全部' }}
                  </button>
                </div>
              </div>

              <!-- 批次内的文件子列表 -->
              <div v-if="!collapsedBatchKeys.has(group.key)" class="batch-files">
                <div
                  v-for="task in group.tasks"
                  :key="task.file_id"
                  class="file-card is-nested"
                  :class="{ 'is-expanded': isFileExpanded(task.file_id) }"
                >
                  <div class="file-card-head" @click="toggleFileExpand(task.file_id)">
                    <div class="file-head-row">
                      <el-icon
                        class="chevron-icon"
                        :class="{ expanded: isFileExpanded(task.file_id) }"
                        :size="11"
                      ><ArrowRight /></el-icon>
                      <UiSpinner v-if="isTaskRunning(task)" :size="12" color="var(--brand)" />
                      <el-icon v-else-if="taskFailOnly(task)" color="var(--bad)" :size="13"><CircleClose /></el-icon>
                      <el-icon v-else-if="taskHasFailures(task) || taskHasPaused(task)" color="var(--warn)" :size="13"><WarningFilled /></el-icon>
                      <el-icon v-else color="var(--good)" :size="13"><CircleCheck /></el-icon>

                      <span class="file-name" :title="task.filename">{{ task.filename }}</span>
                      <span class="file-stat" :class="taskStatClass(task)">{{ compactSummary(task) }}</span>

                      <div class="card-actions" @click.stop>
                        <el-button
                          v-if="taskHasRunning(task)"
                          text
                          size="small"
                          class="icon-action-btn"
                          :icon="VideoPause"
                          :loading="pausingTaskIds.has(task.file_id)"
                          @click="pauseOrResumeTask(task, true)"
                          title="暂停该文件"
                        />
                        <el-button
                          v-if="taskHasPaused(task)"
                          text
                          type="primary"
                          size="small"
                          class="icon-action-btn"
                          :icon="VideoPlay"
                          :loading="resumingTaskIds.has(task.file_id)"
                          @click="pauseOrResumeTask(task, false)"
                          title="继续该文件"
                        />
                        <el-button
                          v-if="hasCancellable(task)"
                          text
                          type="danger"
                          size="small"
                          class="icon-action-btn"
                          :icon="Close"
                          :loading="cancelingTaskIds.has(task.file_id)"
                          @click="confirmCancelAll(task)"
                          title="取消该文件下发"
                        />
                        <el-button
                          v-else
                          text
                          size="small"
                          class="icon-action-btn"
                          :icon="Close"
                          @click="store.dismissDispatchTask(task.file_id)"
                          title="从列表中移除"
                        />
                      </div>
                    </div>
                    <UiProgressBar
                      :value="taskProgress(task)"
                      :indeterminate="taskIndeterminate(task)"
                      :tone="taskTone(task)"
                      size="xs"
                      class="file-progress"
                    />
                  </div>

                  <!-- 展开后的设备明细 -->
                  <div v-if="isFileExpanded(task.file_id)" class="device-list">
                    <div
                      v-for="row in visibleRowsForTask(task).shown"
                      :key="row.device_id"
                      class="device-row"
                    >
                      <div class="device-info">
                        <span class="device-name" :title="deviceNameMap[row.device_id] || row.device_id">
                          {{ deviceNameMap[row.device_id] || row.device_id }}
                        </span>
                        <span class="device-status-text" :class="rowStatusClass(row)">{{ statusText(row) }}</span>
                        <el-button
                          v-if="isRowPausable(row)"
                          text
                          size="small"
                          class="icon-action-btn"
                          :icon="VideoPause"
                          :loading="pausingDeviceKeys.has(rowKey(task, row.device_id))"
                          @click="pauseOrResumeOne(task, row.device_id, true)"
                          title="暂停这台设备"
                        />
                        <el-button
                          v-else-if="row.status === 'paused'"
                          text
                          type="primary"
                          size="small"
                          class="icon-action-btn"
                          :icon="VideoPlay"
                          :loading="resumingDeviceKeys.has(rowKey(task, row.device_id))"
                          @click="pauseOrResumeOne(task, row.device_id, false)"
                          title="继续这台设备"
                        />
                        <el-button
                          v-if="isRowCancellable(row)"
                          text
                          type="danger"
                          size="small"
                          class="compact-text-btn"
                          :loading="cancelingDeviceKeys.has(rowKey(task, row.device_id))"
                          @click="cancelOne(task, row.device_id)"
                        >取消</el-button>
                      </div>
                      <UiProgressBar
                        v-if="row.status === 'downloading' || row.status === 'paused' || row.status === 'completed'"
                        :value="rowProgress(row)"
                        :indeterminate="isRowIndeterminate(row)"
                        :tone="rowTone(row)"
                        size="xs"
                        class="device-progress"
                      />
                      <div v-else-if="row.status === 'failed'" class="device-error">
                        <el-icon color="var(--bad)" :size="12"><CircleClose /></el-icon>
                        <span class="error-text" :title="row.error || '失败'">{{ row.error || '失败' }}</span>
                      </div>
                    </div>

                    <button
                      v-if="visibleRowsForTask(task).hiddenSettledCount > 0"
                      type="button"
                      class="settled-toggle-btn"
                      @click="toggleShowSettled(task.file_id)"
                    >
                      {{ showSettledTaskIds.has(task.file_id)
                        ? '收起已结束设备'
                        : `展开其余 ${visibleRowsForTask(task).hiddenSettledCount} 台已结束设备` }}
                    </button>
                  </div>
                </div>
              </div>
            </div>

            <!-- 单个文件任务卡片 -->
            <div
              v-else
              class="file-card"
              :class="{ 'is-expanded': isFileExpanded(group.tasks[0].file_id) }"
            >
              <div class="file-card-head" @click="toggleFileExpand(group.tasks[0].file_id)">
                <div class="file-head-row">
                  <el-icon
                    class="chevron-icon"
                    :class="{ expanded: isFileExpanded(group.tasks[0].file_id) }"
                    :size="12"
                  ><ArrowRight /></el-icon>
                  <UiSpinner v-if="isTaskRunning(group.tasks[0])" :size="14" color="var(--brand)" />
                  <el-icon v-else-if="taskFailOnly(group.tasks[0])" color="var(--bad)" :size="15"><CircleClose /></el-icon>
                  <el-icon v-else-if="taskHasFailures(group.tasks[0]) || taskHasPaused(group.tasks[0])" color="var(--warn)" :size="15"><WarningFilled /></el-icon>
                  <el-icon v-else color="var(--good)" :size="15"><CircleCheck /></el-icon>

                  <span class="file-name is-primary" :title="group.tasks[0].filename">{{ group.tasks[0].filename }}</span>

                  <div class="card-actions" @click.stop>
                    <el-button
                      v-if="taskHasRunning(group.tasks[0])"
                      text
                      size="small"
                      class="icon-action-btn"
                      :icon="VideoPause"
                      :loading="pausingTaskIds.has(group.tasks[0].file_id)"
                      @click="pauseOrResumeTask(group.tasks[0], true)"
                      title="暂停该文件的全部发送"
                    />
                    <el-button
                      v-if="taskHasPaused(group.tasks[0])"
                      text
                      type="primary"
                      size="small"
                      class="icon-action-btn"
                      :icon="VideoPlay"
                      :loading="resumingTaskIds.has(group.tasks[0].file_id)"
                      @click="pauseOrResumeTask(group.tasks[0], false)"
                      title="继续该文件的全部发送"
                    />
                    <el-button
                      v-if="hasCancellable(group.tasks[0])"
                      text
                      type="danger"
                      size="small"
                      class="compact-text-btn"
                      :loading="cancelingTaskIds.has(group.tasks[0].file_id)"
                      @click="confirmCancelAll(group.tasks[0])"
                    >取消</el-button>
                    <el-button
                      v-else
                      text
                      size="small"
                      class="icon-action-btn"
                      :icon="Close"
                      @click="store.dismissDispatchTask(group.tasks[0].file_id)"
                      title="从列表中移除"
                    />
                  </div>
                </div>

                <div class="single-meta-row">
                  <span class="kind-chip">文件下发</span>
                  <span class="file-stat" :class="taskStatClass(group.tasks[0])">{{ summaryText(group.tasks[0]) }}</span>
                </div>

                <UiProgressBar
                  :value="taskProgress(group.tasks[0])"
                  :indeterminate="taskIndeterminate(group.tasks[0])"
                  :tone="taskTone(group.tasks[0])"
                  size="sm"
                  class="file-progress"
                />
              </div>

              <!-- 展开后的设备明细 -->
              <div v-if="isFileExpanded(group.tasks[0].file_id)" class="device-list">
                <div
                  v-for="row in visibleRowsForTask(group.tasks[0]).shown"
                  :key="row.device_id"
                  class="device-row"
                >
                  <div class="device-info">
                    <span class="device-name" :title="deviceNameMap[row.device_id] || row.device_id">
                      {{ deviceNameMap[row.device_id] || row.device_id }}
                    </span>
                    <span class="device-status-text" :class="rowStatusClass(row)">{{ statusText(row) }}</span>
                    <el-button
                      v-if="isRowPausable(row)"
                      text
                      size="small"
                      class="icon-action-btn"
                      :icon="VideoPause"
                      :loading="pausingDeviceKeys.has(rowKey(group.tasks[0], row.device_id))"
                      @click="pauseOrResumeOne(group.tasks[0], row.device_id, true)"
                      title="暂停这台设备"
                    />
                    <el-button
                      v-else-if="row.status === 'paused'"
                      text
                      type="primary"
                      size="small"
                      class="icon-action-btn"
                      :icon="VideoPlay"
                      :loading="resumingDeviceKeys.has(rowKey(group.tasks[0], row.device_id))"
                      @click="pauseOrResumeOne(group.tasks[0], row.device_id, false)"
                      title="继续这台设备"
                    />
                    <el-button
                      v-if="isRowCancellable(row)"
                      text
                      type="danger"
                      size="small"
                      class="compact-text-btn"
                      :loading="cancelingDeviceKeys.has(rowKey(group.tasks[0], row.device_id))"
                      @click="cancelOne(group.tasks[0], row.device_id)"
                    >取消</el-button>
                  </div>
                  <UiProgressBar
                    v-if="row.status === 'downloading' || row.status === 'paused' || row.status === 'completed'"
                    :value="rowProgress(row)"
                    :indeterminate="isRowIndeterminate(row)"
                    :tone="rowTone(row)"
                    size="xs"
                    class="device-progress"
                  />
                  <div v-else-if="row.status === 'failed'" class="device-error">
                    <el-icon color="var(--bad)" :size="12"><CircleClose /></el-icon>
                    <span class="error-text" :title="row.error || '失败'">{{ row.error || '失败' }}</span>
                  </div>
                </div>

                <button
                  v-if="visibleRowsForTask(group.tasks[0]).hiddenSettledCount > 0"
                  type="button"
                  class="settled-toggle-btn"
                  @click="toggleShowSettled(group.tasks[0].file_id)"
                >
                  {{ showSettledTaskIds.has(group.tasks[0].file_id)
                    ? '收起已结束设备'
                    : `展开其余 ${visibleRowsForTask(group.tasks[0]).hiddenSettledCount} 台已结束设备` }}
                </button>
              </div>
            </div>
          </template>
        </template>

        <!-- ── 文件下发：按设备视图（多文件时快速定位哪台机器卡住或失败） ── -->
        <template v-else-if="tasks.length > 0 && viewMode === 'device'">
          <div v-if="deviceGroups.length === 0" class="filter-empty">
            当前筛选条件下无匹配的设备
          </div>

          <div
            v-for="dg in deviceGroups"
            :key="dg.deviceId"
            class="file-card"
            :class="{ 'is-expanded': expandedDeviceIds.has(dg.deviceId) }"
          >
            <div class="file-card-head" @click="toggleDeviceExpand(dg.deviceId)">
              <div class="file-head-row">
                <el-icon
                  class="chevron-icon"
                  :class="{ expanded: expandedDeviceIds.has(dg.deviceId) }"
                  :size="12"
                ><ArrowRight /></el-icon>
                <UiSpinner v-if="dg.hasRunning" :size="13" color="var(--brand)" />
                <el-icon v-else-if="dg.failCount > 0 && dg.okCount === 0" color="var(--bad)" :size="14"><CircleClose /></el-icon>
                <el-icon v-else-if="dg.failCount > 0 || dg.pausedCount > 0" color="var(--warn)" :size="14"><WarningFilled /></el-icon>
                <el-icon v-else color="var(--good)" :size="14"><CircleCheck /></el-icon>

                <span class="file-name is-primary" :title="dg.deviceName">{{ dg.deviceName }}</span>
                <span class="file-stat" :class="dg.failCount > 0 ? 'is-bad' : (dg.pausedCount > 0 ? 'is-warn' : (dg.hasRunning ? 'is-brand' : 'is-good'))">
                  {{ dg.summaryText }}
                </span>
              </div>
              <UiProgressBar
                :value="dg.progress"
                :indeterminate="dg.indeterminate"
                :tone="dg.tone"
                size="sm"
                class="file-progress"
              />
            </div>

            <div v-if="expandedDeviceIds.has(dg.deviceId)" class="device-list">
              <div
                v-for="entry in dg.entries"
                :key="entry.task.file_id"
                class="device-row"
              >
                <div class="device-info">
                  <el-icon class="row-file-icon" :size="12"><Document /></el-icon>
                  <span class="device-name" :title="entry.task.filename">{{ entry.task.filename }}</span>
                  <span class="device-status-text" :class="rowStatusClass(entry.row)">{{ statusText(entry.row) }}</span>
                  <el-button
                    v-if="isRowPausable(entry.row)"
                    text
                    size="small"
                    class="icon-action-btn"
                    :icon="VideoPause"
                    :loading="pausingDeviceKeys.has(rowKey(entry.task, dg.deviceId))"
                    @click="pauseOrResumeOne(entry.task, dg.deviceId, true)"
                    title="暂停"
                  />
                  <el-button
                    v-else-if="entry.row.status === 'paused'"
                    text
                    type="primary"
                    size="small"
                    class="icon-action-btn"
                    :icon="VideoPlay"
                    :loading="resumingDeviceKeys.has(rowKey(entry.task, dg.deviceId))"
                    @click="pauseOrResumeOne(entry.task, dg.deviceId, false)"
                    title="继续"
                  />
                  <el-button
                    v-if="isRowCancellable(entry.row)"
                    text
                    type="danger"
                    size="small"
                    class="compact-text-btn"
                    :loading="cancelingDeviceKeys.has(rowKey(entry.task, dg.deviceId))"
                    @click="cancelOne(entry.task, dg.deviceId)"
                  >取消</el-button>
                </div>
                <UiProgressBar
                  v-if="entry.row.status === 'downloading' || entry.row.status === 'paused' || entry.row.status === 'completed'"
                  :value="rowProgress(entry.row)"
                  :indeterminate="isRowIndeterminate(entry.row)"
                  :tone="rowTone(entry.row)"
                  size="xs"
                  class="device-progress"
                />
                <div v-else-if="entry.row.status === 'failed'" class="device-error">
                  <el-icon color="var(--bad)" :size="12"><CircleClose /></el-icon>
                  <span class="error-text" :title="entry.row.error || '失败'">{{ entry.row.error || '失败' }}</span>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- ── 远程大文件拉取（从设备下载到本地） ── -->
        <template v-if="pullTasks.length > 0">
          <div v-if="tasks.length > 0" class="section-divider">
            <span>从设备下载 ({{ pullTasks.length }})</span>
          </div>
          <div
            v-for="pt in pullTasks"
            :key="pt.transfer_id"
            class="file-card"
          >
            <div class="file-card-head is-static">
              <div class="file-head-row">
                <el-icon v-if="pt.status === 'done'" color="var(--good)" :size="15"><CircleCheck /></el-icon>
                <el-icon v-else-if="pt.status === 'error'" color="var(--bad)" :size="15"><CircleClose /></el-icon>
                <UiSpinner v-else :size="14" color="var(--brand)" />

                <span class="file-name is-primary" :title="pt.filename">{{ pt.filename }}</span>
                <span class="file-stat" :class="pullStatClass(pt)">{{ pullStatusText(pt) }}</span>

                <el-button
                  v-if="pt.status === 'done' || pt.status === 'error'"
                  text
                  size="small"
                  class="icon-action-btn"
                  :icon="Close"
                  @click="store.dismissRemotePullTask(pt.transfer_id)"
                  title="从列表中移除"
                />
              </div>

              <div class="single-meta-row">
                <span class="kind-chip">从设备下载</span>
                <span class="pull-device-name">{{ deviceNameMap[pt.device_id] || pt.device_id }}</span>
                <span class="flex-spacer" />
                <span v-if="pullRowText(pt)" class="device-status-text">{{ pullRowText(pt) }}</span>
              </div>

              <UiProgressBar
                v-if="pt.status !== 'error'"
                :value="pt.status === 'done' ? 100 : Math.round(pt.progress || 0)"
                :indeterminate="isPullIndeterminate(pt)"
                :tone="pt.status === 'done' ? 'good' : 'brand'"
                size="sm"
                class="file-progress"
              />
              <div v-else class="device-error" style="margin-top: 6px">
                <el-icon color="var(--bad)" :size="12"><CircleClose /></el-icon>
                <span class="error-text" :title="pt.error || '失败'">{{ pt.error || '失败' }}</span>
              </div>
            </div>
          </div>
        </template>
        <!-- ── 跨设备复制（阶段 1：正在从源设备读取，完成后自动转入下方下发进度） ── -->
        <template v-if="copyTasks.length > 0">
          <div v-if="tasks.length > 0 || pullTasks.length > 0" class="section-divider">
            <span>跨设备复制 · 读取源机 ({{ copyTasks.length }})</span>
          </div>
          <div
            v-for="ct in copyTasks"
            :key="ct.copy_id"
            class="file-card"
          >
            <div class="file-card-head is-static">
              <div class="file-head-row">
                <el-icon v-if="ct.stage === 'failed'" color="var(--bad)" :size="15"><CircleClose /></el-icon>
                <UiSpinner v-else :size="14" color="var(--brand)" />

                <span class="file-name is-primary" :title="ct.filename">
                  {{ ct.is_dir ? `[文件夹] ${ct.filename}` : ct.filename }}
                </span>
                <span class="file-stat" :class="ct.stage === 'failed' ? 'is-bad' : 'is-brand'">
                  {{
                    ct.stage === 'failed'
                      ? '失败'
                      : ct.transport === 'p2p_direct'
                        ? '直连准备中'
                        : ct.is_dir
                          ? '打包/读取'
                          : '读取源机'
                  }}
                </span>

                <el-button
                  v-if="ct.stage === 'failed'"
                  text
                  size="small"
                  class="icon-action-btn"
                  :icon="Close"
                  @click="store.dismissDeviceCopyTask(ct.copy_id)"
                  title="从列表中移除"
                />
              </div>

              <div class="single-meta-row">
                <span class="kind-chip">
                  {{ ct.transport === 'p2p_direct' ? 'P2P 直连复制' : '跨设备复制' }}
                </span>
                <span class="pull-device-name">
                  {{ deviceNameMap[ct.source_device_id] || ct.source_device_id }} → {{ ct.target_device_ids.length }} 台
                </span>
                <span class="flex-spacer" />
                <span v-if="ct.stage !== 'failed'" class="device-status-text">
                  {{ ct.progress > 0 ? `${Math.round(ct.progress)}%` : (ct.transport === 'p2p_direct' ? '校验中' : '准备中') }}
                </span>
              </div>

              <UiProgressBar
                v-if="ct.stage !== 'failed'"
                :value="Math.round(ct.progress || 0)"
                :indeterminate="!(ct.progress > 0)"
                tone="brand"
                size="sm"
                class="file-progress"
              />
              <div v-else class="device-error" style="margin-top: 6px">
                <el-icon color="var(--bad)" :size="12"><CircleClose /></el-icon>
                <span class="error-text" :title="ct.error || '复制失败'">{{ ct.error || '复制失败' }}</span>
              </div>
            </div>
          </div>
        </template>
      </div>

      <!-- 空状态 -->
      <div v-else class="empty-state">
        <span>暂无进行中的任务</span>
      </div>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'
import {
  ArrowRight,
  CircleCheck,
  CircleClose,
  Close,
  Delete,
  Document,
  VideoPause,
  VideoPlay,
  WarningFilled,
} from '@element-plus/icons-vue'
import { UiProgressBar, UiSpinner } from '@/components/ui'
import type { UiProgressTone } from '@/components/ui/UiProgressBar.vue'
import { useFileTransferStore, type DispatchTask, type RemotePullTask, type DeviceCopyTask } from '@/stores/fileTransfer'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { useIsMobile } from '@/utils/responsive'

type DispatchRow = ReturnType<typeof store.computeDispatchResultRows>[number]
type StatusFilter = 'all' | 'active' | 'error'
type ViewMode = 'file' | 'device'

interface TaskGroup {
  key: string
  isBatch: boolean
  tasks: DispatchTask[]
  deviceCount: number
  totalItems: number
  okCount: number
  failCount: number
  pausedCount: number
  cancelledCount: number
  hasRunning: boolean
  hasActive: boolean
  hasCancellable: boolean
  progress: number
  indeterminate: boolean
  tone: UiProgressTone
}

interface DeviceGroupEntry {
  task: DispatchTask
  row: DispatchRow
}

interface DeviceGroup {
  deviceId: string
  deviceName: string
  entries: DeviceGroupEntry[]
  okCount: number
  failCount: number
  pausedCount: number
  hasRunning: boolean
  progress: number
  indeterminate: boolean
  tone: UiProgressTone
  summaryText: string
  sortRank: number
}

const store = useFileTransferStore()
const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)

const statusFilter = ref<StatusFilter>('all')
const viewMode = ref<ViewMode>('file')

const expandedFileIds = reactive(new Set<string>())
const manuallyToggledFileIds = new Set<string>()
const collapsedBatchKeys = reactive(new Set<string>())
const showSettledTaskIds = reactive(new Set<string>())
const expandedDeviceIds = reactive(new Set<string>())

const cancelingTaskIds = ref<Set<string>>(new Set())
const cancelingDeviceKeys = ref<Set<string>>(new Set())
const pausingTaskIds = ref<Set<string>>(new Set())
const resumingTaskIds = ref<Set<string>>(new Set())
const pausingDeviceKeys = ref<Set<string>>(new Set())
const resumingDeviceKeys = ref<Set<string>>(new Set())
const pausingBatchKeys = ref<Set<string>>(new Set())
const resumingBatchKeys = ref<Set<string>>(new Set())
const cancelingBatchKeys = ref<Set<string>>(new Set())
const pausingAll = ref(false)
const resumingAll = ref(false)

const tasks = computed<DispatchTask[]>(() => store.dispatchTaskList)
const pullTasks = computed<RemotePullTask[]>(() => store.remotePullTaskList)
const copyTasks = computed<DeviceCopyTask[]>(() => store.deviceCopyTaskList || [])
const totalTaskCount = computed(() => tasks.value.length + pullTasks.value.length + copyTasks.value.length)

// 只有一个下发任务时默认展开设备列表；多文件下发时保持折叠，界面整洁不拥挤
watch(
  () => tasks.value.map(t => t.file_id),
  (ids) => {
    const alive = new Set(ids)
    for (const id of Array.from(expandedFileIds)) {
      if (!alive.has(id)) expandedFileIds.delete(id)
    }
    for (const id of Array.from(manuallyToggledFileIds)) {
      if (!alive.has(id)) manuallyToggledFileIds.delete(id)
    }
    if (ids.length === 1) {
      const only = ids[0]
      if (!manuallyToggledFileIds.has(only)) expandedFileIds.add(only)
    } else if (ids.length > 1) {
      for (const id of ids) {
        if (!manuallyToggledFileIds.has(id)) expandedFileIds.delete(id)
      }
    }
    if (ids.length <= 1 && viewMode.value === 'device') {
      viewMode.value = 'file'
    }
  },
  { immediate: true },
)

const deviceNameMap = computed(() => {
  const map: Record<string, string> = {}
  for (const d of devicesStore.devices) {
    map[d.id] = deviceDisplayName(d)
  }
  return map
})

const hasAnyRunning = computed(() => tasks.value.some(task => taskHasRunning(task)))
const hasAnyPaused = computed(() => tasks.value.some(task => taskHasPaused(task)))
const hasAnySettled = computed(() =>
  tasks.value.some(task => isTaskAllSettled(task))
  || pullTasks.value.some(pt => pt.status === 'done' || pt.status === 'error')
  || copyTasks.value.some(ct => ct.stage === 'failed'),
)

const activeTaskCount = computed(() => tasks.value.filter(t => !isTaskAllSettled(t)).length)
const failedTaskCount = computed(() => tasks.value.filter(t => taskHasFailures(t)).length)

// ── 单行/单任务进度与色调计算 ──
function rowProgress(row: { status?: string; progress?: number; phase?: string; phase_progress?: number }): number {
  if (row.status === 'completed') return 100
  if (row.phase === 'copying' || row.phase === 'verifying') {
    return Math.round(row.phase_progress || 0)
  }
  return Math.round(row.progress || 0)
}

function isRowIndeterminate(row: { status?: string; progress?: number; phase?: string; phase_progress?: number }): boolean {
  if (row.status !== 'downloading') return false
  return rowProgress(row) <= 0
}

function rowTone(row: { status?: string; ok?: boolean }): UiProgressTone {
  if (row.status === 'completed' && row.ok) return 'good'
  if (row.status === 'paused') return 'warn'
  if (row.status === 'failed') return 'bad'
  return 'brand'
}

function rowStatusClass(row: { status?: string }): string {
  if (row.status === 'failed') return 'is-bad'
  if (row.status === 'paused') return 'is-warn'
  if (row.status === 'completed') return 'is-good'
  if (row.status === 'downloading') return 'is-brand'
  return ''
}

function isTaskAllSettled(task: DispatchTask): boolean {
  const s = store.computeDispatchSummary(task)
  return s.total > 0 && s.downloadingCount === 0 && s.queuedCount === 0 && s.pausedCount === 0
}

function hasCancellable(task: DispatchTask): boolean {
  const s = store.computeDispatchSummary(task)
  return s.downloadingCount > 0 || s.queuedCount > 0 || s.pausedCount > 0
}

function taskHasRunning(task: DispatchTask): boolean {
  const s = store.computeDispatchSummary(task)
  return s.downloadingCount > 0 || s.queuedCount > 0
}

function isTaskRunning(task: DispatchTask): boolean {
  return taskHasRunning(task)
}

function taskHasPaused(task: DispatchTask): boolean {
  return store.computeDispatchSummary(task).pausedCount > 0
}

function taskHasFailures(task: DispatchTask): boolean {
  return store.computeDispatchSummary(task).failCount > 0
}

function taskFailOnly(task: DispatchTask): boolean {
  const s = store.computeDispatchSummary(task)
  return s.failCount > 0 && s.okCount === 0 && s.downloadingCount === 0 && s.queuedCount === 0 && s.pausedCount === 0
}

function taskProgress(task: DispatchTask): number {
  const rows = store.computeDispatchResultRows(task)
  if (rows.length === 0) return 0
  let sum = 0
  for (const r of rows) {
    if (r.status === 'completed') sum += 100
    else if (r.status === 'downloading' || r.status === 'paused') sum += rowProgress(r)
  }
  return Math.round(sum / rows.length)
}

function taskIndeterminate(task: DispatchTask): boolean {
  const s = store.computeDispatchSummary(task)
  if (s.downloadingCount === 0 && s.queuedCount === 0) return false
  return taskProgress(task) <= 0
}

function taskTone(task: DispatchTask): UiProgressTone {
  const s = store.computeDispatchSummary(task)
  if (s.downloadingCount > 0 || s.queuedCount > 0) return 'brand'
  if (s.pausedCount > 0) return 'warn'
  if (s.failCount > 0 && s.okCount === 0 && s.cancelledCount === 0) return 'bad'
  if (s.failCount > 0) return 'warn'
  if (isTaskAllSettled(task)) return 'good'
  return 'brand'
}

function taskStatClass(task: DispatchTask): string {
  const tone = taskTone(task)
  if (tone === 'bad') return 'is-bad'
  if (tone === 'warn') return 'is-warn'
  if (tone === 'good') return 'is-good'
  return 'is-brand'
}

function summaryText(task: DispatchTask): string {
  const s = store.computeDispatchSummary(task)
  const parts: string[] = [`${s.okCount}/${s.total} 完成`]
  if (s.failCount > 0) parts.push(`${s.failCount} 失败`)
  if (s.pausedCount > 0) parts.push(`${s.pausedCount} 暂停`)
  if (s.cancelledCount > 0) parts.push(`${s.cancelledCount} 取消`)
  return parts.join(' · ')
}

function compactSummary(task: DispatchTask): string {
  const s = store.computeDispatchSummary(task)
  if (s.failCount > 0) return `${s.okCount}/${s.total} · ${s.failCount}失败`
  if (s.pausedCount > 0) return `${s.okCount}/${s.total} · 暂停`
  if (isTaskAllSettled(task)) return `${s.okCount}/${s.total}`
  const pct = taskProgress(task)
  return pct > 0 ? `${s.okCount}/${s.total} · ${pct}%` : `${s.okCount}/${s.total}`
}

// ── 顶部全局总览 ──
const overallProgress = computed(() => {
  let sum = 0
  let count = 0
  for (const t of tasks.value) {
    const rows = store.computeDispatchResultRows(t)
    for (const r of rows) {
      count++
      if (r.status === 'completed') sum += 100
      else if (r.status === 'downloading' || r.status === 'paused') sum += rowProgress(r)
    }
  }
  for (const pt of pullTasks.value) {
    count++
    if (pt.status === 'done') sum += 100
    else if (pt.status !== 'error') sum += Math.round(pt.progress || 0)
  }
  return count > 0 ? Math.round(sum / count) : 0
})

const overallIndeterminate = computed(() => {
  const anyActivePull = pullTasks.value.some(pt => pt.status !== 'done' && pt.status !== 'error')
  if (!hasAnyRunning.value && !anyActivePull) return false
  return overallProgress.value <= 0
})

const overallTone = computed<UiProgressTone>(() => {
  const agg = store.aggregatedDispatchSummary
  const pullActive = pullTasks.value.some(pt => pt.status !== 'done' && pt.status !== 'error')
  const pullErr = pullTasks.value.filter(pt => pt.status === 'error').length
  const pullOk = pullTasks.value.filter(pt => pt.status === 'done').length
  if (agg.downloadingCount > 0 || agg.queuedCount > 0 || pullActive) return 'brand'
  if (agg.pausedCount > 0) return 'warn'
  const totalFail = agg.failCount + pullErr
  const totalOk = agg.okCount + pullOk
  if (totalFail > 0 && totalOk === 0) return 'bad'
  if (totalFail > 0) return 'warn'
  return 'good'
})

const overviewSummaryText = computed(() => {
  const parts: string[] = []
  if (tasks.value.length > 0) {
    const agg = store.aggregatedDispatchSummary
    parts.push(`${tasks.value.length} 个文件`)
    parts.push(`${agg.okCount}/${agg.total} 完成`)
    if (agg.failCount > 0) parts.push(`${agg.failCount} 失败`)
    if (agg.pausedCount > 0) parts.push(`${agg.pausedCount} 暂停`)
  }
  if (pullTasks.value.length > 0) {
    parts.push(`${pullTasks.value.length} 个下载`)
  }
  return parts.join(' · ')
})

// ── 筛选 + 批次分组 ──
const filteredTasks = computed<DispatchTask[]>(() => {
  return tasks.value.filter(task => {
    if (statusFilter.value === 'active') return !isTaskAllSettled(task)
    if (statusFilter.value === 'error') return taskHasFailures(task)
    return true
  })
})

const displayGroups = computed<TaskGroup[]>(() => {
  const bucketMap = new Map<string, DispatchTask[]>()
  const order: string[] = []

  for (const task of filteredTasks.value) {
    const key = task.batch_id ? `batch:${task.batch_id}` : `single:${task.file_id}`
    if (!bucketMap.has(key)) {
      bucketMap.set(key, [])
      order.push(key)
    }
    bucketMap.get(key)!.push(task)
  }

  return order.map(key => {
    const groupTasks = bucketMap.get(key)!
    const isBatch = key.startsWith('batch:') && groupTasks.length > 1
    const deviceSet = new Set<string>()
    let totalItems = 0
    let okCount = 0
    let failCount = 0
    let pausedCount = 0
    let cancelledCount = 0
    let downloadingCount = 0
    let queuedCount = 0
    let pctSum = 0

    for (const t of groupTasks) {
      const s = store.computeDispatchSummary(t)
      totalItems += s.total
      okCount += s.okCount
      failCount += s.failCount
      pausedCount += s.pausedCount
      cancelledCount += s.cancelledCount
      downloadingCount += s.downloadingCount
      queuedCount += s.queuedCount
      for (const did of t.target_device_ids) deviceSet.add(did)
      const rows = store.computeDispatchResultRows(t)
      for (const r of rows) {
        if (r.status === 'completed') pctSum += 100
        else if (r.status === 'downloading' || r.status === 'paused') pctSum += rowProgress(r)
      }
    }

    const hasRunning = downloadingCount > 0 || queuedCount > 0
    const hasActive = hasRunning
    const hasCancellable = hasRunning || pausedCount > 0
    const progress = totalItems > 0 ? Math.round(pctSum / totalItems) : 0
    const indeterminate = hasRunning && progress <= 0

    let tone: UiProgressTone = 'brand'
    if (hasRunning) tone = 'brand'
    else if (pausedCount > 0) tone = 'warn'
    else if (failCount > 0 && okCount === 0 && cancelledCount === 0) tone = 'bad'
    else if (failCount > 0) tone = 'warn'
    else tone = 'good'

    return {
      key,
      isBatch,
      tasks: groupTasks,
      deviceCount: deviceSet.size,
      totalItems,
      okCount,
      failCount,
      pausedCount,
      cancelledCount,
      hasRunning,
      hasActive,
      hasCancellable,
      progress,
      indeterminate,
      tone,
    }
  })
})

// ── 按设备聚合视图 ──
const ROW_SORT_ORDER: Record<string, number> = {
  failed: 0,
  downloading: 1,
  paused: 2,
  queued: 3,
  completed: 4,
  cancelled: 5,
}

function sortRowsByPriority(rows: DispatchRow[]): DispatchRow[] {
  return rows.slice().sort((a, b) => {
    const pa = ROW_SORT_ORDER[a.status] ?? 9
    const pb = ROW_SORT_ORDER[b.status] ?? 9
    if (pa !== pb) return pa - pb
    const na = deviceNameMap.value[a.device_id] || a.device_id
    const nb = deviceNameMap.value[b.device_id] || b.device_id
    return na.localeCompare(nb)
  })
}

function visibleRowsForTask(task: DispatchTask): { shown: DispatchRow[]; hiddenSettledCount: number } {
  const sorted = sortRowsByPriority(store.computeDispatchResultRows(task))
  if (showSettledTaskIds.has(task.file_id)) {
    return { shown: sorted, hiddenSettledCount: 0 }
  }
  const activeOrFailed = sorted.filter(r => r.status !== 'completed' && r.status !== 'cancelled')
  const settled = sorted.filter(r => r.status === 'completed' || r.status === 'cancelled')

  // 当存在传输中/失败设备且已结束设备较多时，默认收起已结束尾项，让重点立即可见
  if (activeOrFailed.length > 0 && settled.length > 3) {
    return { shown: activeOrFailed, hiddenSettledCount: settled.length }
  }
  if (activeOrFailed.length === 0 && settled.length > 8) {
    return { shown: settled.slice(0, 6), hiddenSettledCount: settled.length - 6 }
  }
  return { shown: sorted, hiddenSettledCount: 0 }
}

const deviceGroups = computed<DeviceGroup[]>(() => {
  const map = new Map<string, DeviceGroupEntry[]>()
  for (const task of tasks.value) {
    const rows = store.computeDispatchResultRows(task)
    for (const row of rows) {
      if (!map.has(row.device_id)) map.set(row.device_id, [])
      map.get(row.device_id)!.push({ task, row })
    }
  }

  const out: DeviceGroup[] = []
  for (const [deviceId, entries] of map.entries()) {
    let okCount = 0
    let failCount = 0
    let pausedCount = 0
    let runningCount = 0
    let pctSum = 0

    for (const { row } of entries) {
      if (row.status === 'completed') {
        okCount++
        pctSum += 100
      } else if (row.status === 'failed') {
        failCount++
      } else if (row.status === 'paused') {
        pausedCount++
        pctSum += rowProgress(row)
      } else if (row.status === 'downloading' || row.status === 'queued') {
        runningCount++
        pctSum += rowProgress(row)
      }
    }

    const hasRunning = runningCount > 0
    if (statusFilter.value === 'active' && !hasRunning && pausedCount === 0) continue
    if (statusFilter.value === 'error' && failCount === 0) continue

    const progress = entries.length > 0 ? Math.round(pctSum / entries.length) : 0
    const indeterminate = hasRunning && progress <= 0
    let tone: UiProgressTone = 'brand'
    if (hasRunning) tone = 'brand'
    else if (pausedCount > 0) tone = 'warn'
    else if (failCount > 0 && okCount === 0) tone = 'bad'
    else if (failCount > 0) tone = 'warn'
    else tone = 'good'

    const parts = [`${okCount}/${entries.length} 文件`]
    if (failCount > 0) parts.push(`${failCount} 失败`)
    else if (pausedCount > 0) parts.push(`${pausedCount} 暂停`)

    const sortRank = failCount > 0 ? 0 : (hasRunning ? 1 : (pausedCount > 0 ? 2 : 3))

    out.push({
      deviceId,
      deviceName: deviceNameMap.value[deviceId] || deviceId,
      entries: entries.slice().sort((a, b) => (ROW_SORT_ORDER[a.row.status] ?? 9) - (ROW_SORT_ORDER[b.row.status] ?? 9)),
      okCount,
      failCount,
      pausedCount,
      hasRunning,
      progress,
      indeterminate,
      tone,
      summaryText: parts.join(' · '),
      sortRank,
    })
  }

  return out.sort((a, b) => {
    if (a.sortRank !== b.sortRank) return a.sortRank - b.sortRank
    return a.deviceName.localeCompare(b.deviceName)
  })
})

// ── 折叠/展开交互 ──
function isFileExpanded(fileId: string): boolean {
  return expandedFileIds.has(fileId)
}

function toggleFileExpand(fileId: string) {
  manuallyToggledFileIds.add(fileId)
  if (expandedFileIds.has(fileId)) expandedFileIds.delete(fileId)
  else expandedFileIds.add(fileId)
}

function toggleBatchCollapse(key: string) {
  if (collapsedBatchKeys.has(key)) collapsedBatchKeys.delete(key)
  else collapsedBatchKeys.add(key)
}

function isGroupAllExpanded(group: TaskGroup): boolean {
  return group.tasks.every(t => expandedFileIds.has(t.file_id))
}

function toggleAllFilesInGroup(group: TaskGroup) {
  const collapse = isGroupAllExpanded(group)
  for (const t of group.tasks) {
    manuallyToggledFileIds.add(t.file_id)
    if (collapse) expandedFileIds.delete(t.file_id)
    else expandedFileIds.add(t.file_id)
  }
}

function toggleShowSettled(fileId: string) {
  if (showSettledTaskIds.has(fileId)) showSettledTaskIds.delete(fileId)
  else showSettledTaskIds.add(fileId)
}

function toggleDeviceExpand(deviceId: string) {
  if (expandedDeviceIds.has(deviceId)) expandedDeviceIds.delete(deviceId)
  else expandedDeviceIds.add(deviceId)
}

// ── 文案 & 远程拉取 ──
function statusText(row: { status?: string; progress?: number; phase?: string; phase_progress?: number; detail?: string }): string {
  if (row.status === 'paused') {
    const phasePct = Math.round(row.phase_progress || row.progress || 0)
    return phasePct > 0 ? `已暂停 ${phasePct}%` : '已暂停'
  }
  if (row.status === 'downloading') {
    const phasePct = Math.round(row.phase_progress || 0)
    if (row.phase === 'copying') return phasePct > 0 ? `正在复制 ${phasePct}%` : '正在保存'
    if (row.phase === 'verifying') return phasePct > 0 ? `正在校验 ${phasePct}%` : '正在校验'
    const pct = Math.round(row.progress || 0)
    return pct > 0 ? `${pct}%` : '等待中'
  }
  if (row.status === 'completed') return '完成'
  if (row.status === 'queued') return '已排队'
  if (row.status === 'cancelled') return '已取消'
  if (row.status === 'failed') return '失败'
  return ''
}

function pullStatClass(pt: RemotePullTask): string {
  if (pt.status === 'done') return 'is-good'
  if (pt.status === 'error') return 'is-bad'
  return 'is-brand'
}

function pullStatusText(pt: RemotePullTask): string {
  switch (pt.status) {
    case 'pending': return '准备中'
    case 'uploading': return '传输中'
    case 'ready': return '即将开始'
    case 'fetching': return '下载中'
    case 'done': return '完成'
    case 'error': return '失败'
    default: return ''
  }
}

function pullRowText(pt: RemotePullTask): string {
  if (pt.status === 'uploading' || pt.status === 'pending') {
    const pct = Math.round(pt.progress || 0)
    return pct > 0 ? `${pct}%` : '等待中'
  }
  if (pt.status === 'fetching') return '保存到本地…'
  if (pt.status === 'done') return '完成'
  return ''
}

function isPullIndeterminate(pt: RemotePullTask): boolean {
  if (pt.status === 'pending' || pt.status === 'ready' || pt.status === 'fetching') return true
  if (pt.status === 'uploading' && !(pt.progress > 0)) return true
  return false
}

function isRowCancellable(row: { status?: string }): boolean {
  return row.status === 'downloading' || row.status === 'queued' || row.status === 'paused'
}

function isRowPausable(row: { status?: string }): boolean {
  return row.status === 'downloading' || row.status === 'queued'
}

function rowKey(task: DispatchTask, deviceId: string): string {
  return `${task.file_id}::${deviceId}`
}

// ── 操作动作 ──
async function confirmCancelBatch(group: TaskGroup) {
  try {
    await ElMessageBox.confirm(
      `确认取消这批共 ${group.tasks.length} 个文件的下发任务？仍在下载或排队的设备将被中止。`,
      '取消批次下发',
      { confirmButtonText: '取消批次', cancelButtonText: '返回', type: 'warning' },
    )
  } catch {
    return
  }
  cancelingBatchKeys.value.add(group.key)
  try {
    const ids = group.tasks.filter(t => hasCancellable(t)).map(t => t.file_id)
    const ok = await store.cancelDispatchTasks(ids)
    if (!ok) ElMessage.warning('部分文件取消失败，请重试')
  } finally {
    cancelingBatchKeys.value.delete(group.key)
  }
}

async function pauseOrResumeBatch(group: TaskGroup, paused: boolean) {
  const busy = paused ? pausingBatchKeys : resumingBatchKeys
  busy.value.add(group.key)
  try {
    const ids = group.tasks
      .filter(t => (paused ? taskHasRunning(t) : taskHasPaused(t)))
      .map(t => t.file_id)
    const ok = await store.setDispatchTasksPaused(ids, paused)
    if (!ok) ElMessage.warning(paused ? '部分文件暂停失败，请重试' : '部分文件恢复失败，请重试')
  } finally {
    busy.value.delete(group.key)
  }
}

function dismissBatch(group: TaskGroup) {
  for (const t of group.tasks) {
    store.dismissDispatchTask(t.file_id)
  }
}

async function confirmCancelAll(task: DispatchTask) {
  try {
    await ElMessageBox.confirm(
      `确认取消"${task.filename}"的下发任务？仍在下载或排队的设备将被中止。`,
      '取消下发任务',
      { confirmButtonText: '取消任务', cancelButtonText: '返回', type: 'warning' },
    )
  } catch {
    return
  }
  cancelingTaskIds.value.add(task.file_id)
  try {
    const ok = await store.cancelDispatchTask(task.file_id)
    if (!ok) ElMessage.error('取消失败')
  } finally {
    cancelingTaskIds.value.delete(task.file_id)
  }
}

async function cancelOne(task: DispatchTask, deviceId: string) {
  const key = rowKey(task, deviceId)
  cancelingDeviceKeys.value.add(key)
  try {
    const ok = await store.cancelDispatchDevice(task.file_id, deviceId)
    if (!ok) ElMessage.error('取消失败')
  } finally {
    cancelingDeviceKeys.value.delete(key)
  }
}

async function pauseOrResumeAll(paused: boolean) {
  const busy = paused ? pausingAll : resumingAll
  busy.value = true
  try {
    const ok = await store.setAllDispatchesPaused(paused)
    if (!ok) ElMessage.warning(paused ? '部分任务暂停失败，请重试' : '部分任务恢复失败，请重试')
  } finally {
    busy.value = false
  }
}

async function pauseOrResumeTask(task: DispatchTask, paused: boolean) {
  const busy = paused ? pausingTaskIds : resumingTaskIds
  busy.value.add(task.file_id)
  try {
    const ok = await store.setDispatchTaskPaused(task.file_id, paused)
    if (!ok) ElMessage.error(paused ? '暂停失败' : '恢复失败')
  } finally {
    busy.value.delete(task.file_id)
  }
}

async function pauseOrResumeOne(task: DispatchTask, deviceId: string, paused: boolean) {
  const key = rowKey(task, deviceId)
  const busy = paused ? pausingDeviceKeys : resumingDeviceKeys
  busy.value.add(key)
  try {
    const ok = await store.setDispatchDevicePaused(task.file_id, deviceId, paused)
    if (!ok) ElMessage.error(paused ? '暂停失败' : '恢复失败')
  } finally {
    busy.value.delete(key)
  }
}
</script>

<style lang="scss">
.progress-drawer-overlay {
  background: transparent !important;
}

.global-progress-drawer {
  .el-drawer__body {
    padding: 0;
  }
}
</style>

<style scoped lang="scss">
.drawer-inner {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--surface);
}

.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--line);
  flex-shrink: 0;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.header-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-900);
}

.header-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  background: var(--brand-soft);
  color: var(--brand-ink);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.drawer-overview {
  padding: 12px 16px;
  background: var(--surface-2);
  border-bottom: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex-shrink: 0;
}

.overview-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.overview-summary {
  font-size: 12px;
  color: var(--ink-600);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.overview-pct {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-900);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.overview-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 2px;
}

.filter-pills {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.filter-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--ink-500);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;

  &:hover {
    background: var(--surface);
    color: var(--ink-900);
  }

  &.active {
    background: var(--surface);
    border-color: var(--line);
    color: var(--ink-900);
    font-weight: 600;
  }

  &.is-danger {
    color: var(--bad);

    &.active {
      background: var(--bad-soft);
      border-color: color-mix(in srgb, var(--bad) 30%, transparent);
    }
  }
}

.pill-num {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  opacity: 0.85;
}

.view-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 7px;
  background: var(--surface);
  border: 1px solid var(--line);
  flex-shrink: 0;
}

.view-tab {
  height: 22px;
  padding: 0 8px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--ink-500);
  font: inherit;
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;

  &.active {
    background: var(--brand-soft);
    color: var(--brand-ink);
    font-weight: 600;
  }
}

.task-list {
  flex: 1;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.filter-empty {
  padding: 32px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--ink-400);
}

.batch-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  overflow: hidden;
}

.batch-header {
  padding: 11px 12px 10px;
  background: var(--surface-2);
  cursor: pointer;
  user-select: none;
}

.batch-header-top {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.batch-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
  white-space: nowrap;
}

.batch-sub {
  font-size: 11px;
  color: var(--ink-400);
  white-space: nowrap;
}

.batch-progress {
  margin-top: 8px;
}

.batch-meta-row {
  margin-top: 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  color: var(--ink-500);
}

.meta-counts {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-variant-numeric: tabular-nums;
}

.meta-bad { color: var(--bad); font-weight: 500; }
.meta-warn { color: var(--warn); font-weight: 500; }
.meta-muted { color: var(--ink-400); }

.inline-link-btn {
  border: none;
  background: transparent;
  padding: 0;
  font: inherit;
  font-size: 11px;
  color: var(--brand);
  cursor: pointer;
  flex-shrink: 0;

  &:hover {
    text-decoration: underline;
  }
}

.batch-files {
  display: flex;
  flex-direction: column;
  border-top: 1px solid var(--line-soft);
}

.file-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  overflow: hidden;

  &.is-nested {
    border: none;
    border-radius: 0;
    border-bottom: 1px solid var(--line-soft);

    &:last-child {
      border-bottom: none;
    }
  }
}

.file-card-head {
  padding: 10px 12px;
  cursor: pointer;
  user-select: none;
  transition: background-color 0.15s ease;

  &:hover:not(.is-static) {
    background: var(--surface-2);
  }

  &.is-static {
    cursor: default;
  }
}

.file-head-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.chevron-icon {
  color: var(--ink-400);
  flex-shrink: 0;
  transition: transform 0.18s ease;

  &.expanded {
    transform: rotate(90deg);
  }
}

.file-name {
  flex: 1;
  min-width: 0;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-900);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;

  &.is-primary {
    font-size: 13px;
    font-weight: 600;
  }
}

.file-stat {
  flex-shrink: 0;
  font-size: 11px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--ink-500);
  white-space: nowrap;

  &.is-brand { color: var(--brand); }
  &.is-good { color: var(--good); }
  &.is-warn { color: var(--warn); }
  &.is-bad { color: var(--bad); }
}

.single-meta-row {
  margin-top: 5px;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
}

.kind-chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  color: var(--ink-500);
  font-size: 11px;
  flex-shrink: 0;
}

.pull-device-name {
  color: var(--ink-600);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.file-progress {
  margin-top: 7px;
}

.card-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.icon-action-btn,
.compact-text-btn {
  padding: 0 4px;
  height: 22px;
  min-height: 22px;
  margin-left: 0 !important;
}

.flex-spacer {
  flex: 1;
}

.device-list {
  padding: 4px 12px 8px 26px;
  background: var(--surface-2);
  border-top: 1px solid var(--line-soft);
}

.device-row {
  padding: 6px 0;
  border-bottom: 1px solid var(--line-soft);

  &:last-of-type {
    border-bottom: none;
  }
}

.device-info {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.row-file-icon {
  color: var(--ink-400);
  flex-shrink: 0;
}

.device-name {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: var(--ink-700);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.device-status-text {
  font-size: 11px;
  color: var(--ink-500);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;

  &.is-brand { color: var(--brand); }
  &.is-good { color: var(--good); }
  &.is-warn { color: var(--warn); }
  &.is-bad { color: var(--bad); }
}

.device-progress {
  margin-top: 4px;
}

.device-error {
  margin-top: 3px;
  display: flex;
  align-items: center;
  gap: 4px;
}

.error-text {
  font-size: 11px;
  color: var(--bad);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.settled-toggle-btn {
  width: 100%;
  margin-top: 4px;
  padding: 5px 8px;
  border: 1px dashed var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--ink-500);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
  transition: color 0.15s ease, border-color 0.15s ease, background-color 0.15s ease;

  &:hover {
    color: var(--ink-900);
    border-color: var(--ink-300);
    background: var(--surface);
  }
}

.section-divider {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--ink-400);

  &::after {
    content: '';
    flex: 1;
    height: 1px;
    background: var(--line-soft);
  }
}

.empty-state {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--ink-400);
  font-size: 13px;
  padding: 40px 0;
}
</style>
