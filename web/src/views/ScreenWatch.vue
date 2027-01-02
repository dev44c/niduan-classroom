<template>
  <div
    ref="wallRootRef"
    class="sw-wall"
    :class="{ 'is-fullscreen': isFullscreen, 'is-mobile': isMobile }"
  >
    <!-- 顶部监控控制条 -->
    <div class="sw-bar">
      <div class="sw-bar-left">
        <!-- 监看范围切换 -->
        <el-select
          v-model="scopeSelectValue"
          class="sw-scope-select"
          size="default"
          @change="onScopeSelectChange"
        >
          <el-option label="全部设备" value="all" />
          <el-option
            v-if="devicesStore.checkinSessionActive"
            :label="`已签到学生 (${checkedInOnlineCount})`"
            value="checked_in"
          />
          <el-option
            :label="`星标关注 (${pinnedIds.length})`"
            value="pinned"
          />
          <el-option
            :label="`指定设备 (${customDeviceIds.length})`"
            value="custom"
          />
          <el-option-group v-if="groupsStore.groups.length > 0" label="按班级监看">
            <el-option
              v-for="g in groupScopeOptions"
              :key="g.id"
              :label="`${g.name} (${g.online}/${g.total})`"
              :value="`group:${g.id}`"
            />
          </el-option-group>
        </el-select>

        <!-- 指定设备挑选按钮 -->
        <UiButton
          v-if="scopeMode === 'custom'"
          size="sm"
          @click="openCustomPicker"
        >
          挑选设备 ({{ customDeviceIds.length }})
        </UiButton>

        <!-- 快速搜索 -->
        <el-input
          v-model="searchQuery"
          class="sw-search"
          placeholder="搜学生 / 机位 / 运行程序"
          clearable
          :prefix-icon="Search"
        />

        <!-- 实时监控状态胶囊 -->
        <div class="sw-status-pill" :class="statusPillClass" :title="statusPillTooltip">
          <span class="sw-status-dot" />
          <span class="sw-status-text">{{ statusPillText }}</span>
        </div>
      </div>

      <div class="sw-bar-right">
        <!-- 分屏格局切换 -->
        <UiSegmented
          v-if="!isMobile"
          v-model="layoutMode"
          :options="layoutOptions"
          size="sm"
        />
        <el-select
          v-else
          v-model="layoutMode"
          size="small"
          class="sw-mobile-layout"
        >
          <el-option v-for="o in layoutOptions" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>

        <!-- 分页与自动轮巡（固定分屏且超过一页时显示） -->
        <div v-if="pagination.totalPages > 1" class="sw-pager">
          <el-button
            size="small"
            circle
            :icon="ArrowLeft"
            title="上一页"
            @click="stepPage(-1)"
          />
          <span class="sw-page-indicator">{{ pagination.page }} / {{ pagination.totalPages }}</span>
          <el-button
            size="small"
            circle
            :icon="ArrowRight"
            title="下一页"
            @click="stepPage(1)"
          />

          <el-dropdown trigger="click" @command="onPatrolIntervalCommand">
            <el-button
              size="small"
              :type="patrolIntervalSec > 0 ? 'primary' : 'default'"
              :plain="patrolIntervalSec > 0"
              class="sw-patrol-btn"
              title="定时自动翻页轮巡"
            >
              <el-icon><Timer /></el-icon>
              <span>{{ patrolLabel }}</span>
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item :command="0" :class="{ 'is-active': patrolIntervalSec === 0 }">关闭自动轮巡</el-dropdown-item>
                <el-dropdown-item :command="10" :class="{ 'is-active': patrolIntervalSec === 10 }">每 10 秒切页</el-dropdown-item>
                <el-dropdown-item :command="15" :class="{ 'is-active': patrolIntervalSec === 15 }">每 15 秒切页</el-dropdown-item>
                <el-dropdown-item :command="30" :class="{ 'is-active': patrolIntervalSec === 30 }">每 30 秒切页</el-dropdown-item>
                <el-dropdown-item :command="60" :class="{ 'is-active': patrolIntervalSec === 60 }">每 60 秒切页</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>

        <!-- 画面与显示设置弹出层（无需停止推流，即时热生效） -->
        <el-popover placement="bottom-end" :width="320" trigger="click">
          <template #reference>
            <el-button size="small" :icon="Setting" title="画质与显示设置">
              <span v-if="!isMobile">{{ activeQualityBadge }}</span>
            </el-button>
          </template>
          <div class="sw-settings-pop">
            <div class="sw-pop-section">
              <div class="sw-pop-title">
                <span>画质档位</span>
                <span class="sw-pop-meta">
                  {{ resolvedParams.max_width }}×{{ resolvedParams.max_height }} · {{ resolvedParams.fps }}fps · Q{{ resolvedParams.quality }}
                </span>
              </div>
              <UiSegmented v-model="qualityMode" :options="qualityOptions" size="sm" />
              <div v-if="qualityMode === 'auto'" class="sw-pop-hint">
                根据分屏大小自动匹配清晰度，单机放大自动升至 720p。
              </div>
            </div>

            <div v-if="qualityMode === 'custom'" class="sw-pop-section sw-custom-grid">
              <div class="sw-pop-row">
                <span>分辨率</span>
                <el-select v-model="customResKey" size="small" style="width: 155px">
                  <el-option
                    v-for="p in CUSTOM_RESOLUTION_PRESETS"
                    :key="p.key"
                    :label="p.label"
                    :value="p.key"
                  />
                </el-select>
              </div>
              <div class="sw-pop-row">
                <span>帧率 (FPS)</span>
                <el-input-number
                  v-model="customFps"
                  size="small"
                  :min="0.5"
                  :max="5"
                  :step="0.5"
                  :precision="1"
                  controls-position="right"
                  style="width: 100px"
                />
              </div>
              <div class="sw-pop-row">
                <span>压缩画质</span>
                <el-input-number
                  v-model="customQuality"
                  size="small"
                  :min="20"
                  :max="90"
                  :step="5"
                  controls-position="right"
                  style="width: 100px"
                />
              </div>
            </div>

            <div class="sw-pop-divider" />

            <div class="sw-pop-section">
              <div class="sw-pop-row">
                <span>显示离线设备</span>
                <el-switch v-model="showOffline" size="small" />
              </div>
              <div class="sw-pop-row">
                <span>卡片显示前台应用</span>
                <el-switch v-model="showForeground" size="small" />
              </div>
              <div class="sw-pop-row">
                <span>星标机位跨页常驻</span>
                <el-switch v-model="pinAcrossPages" size="small" />
              </div>
              <div class="sw-pop-row">
                <span>画面填充方式</span>
                <el-radio-group v-model="fitMode" size="small">
                  <el-radio-button value="contain">完整</el-radio-button>
                  <el-radio-button value="cover">铺满</el-radio-button>
                </el-radio-group>
              </div>
            </div>
          </div>
        </el-popover>

        <!-- 暂停 / 恢复冻结 -->
        <el-button
          v-if="monitoringActive"
          size="small"
          :type="paused ? 'warning' : 'default'"
          :plain="paused"
          :icon="paused ? VideoPlay : VideoPause"
          :title="paused ? '恢复实时画面' : '冻结当前墙面并暂停推流'"
          @click="togglePause"
        >
          <span v-if="!isMobile">{{ paused ? '继续' : '暂停' }}</span>
        </el-button>

        <!-- 全屏监控墙 -->
        <el-button
          size="small"
          :icon="FullScreen"
          :title="isFullscreen ? '退出全屏 (Esc)' : '全屏监控墙'"
          @click="toggleFullscreen"
        />

        <!-- 启停主按钮 -->
        <UiButton
          v-if="!monitoringActive"
          variant="primary"
          size="sm"
          :loading="store.loading"
          @click="startMonitoring"
        >
          开始监看
        </UiButton>
        <UiButton
          v-else
          variant="danger"
          size="sm"
          :loading="store.loading"
          @click="stopMonitoring"
        >
          停止
        </UiButton>
      </div>
    </div>

    <!-- 错误提示 -->
    <el-alert
      v-if="store.error"
      :title="store.error"
      type="error"
      show-icon
      closable
      class="sw-alert"
      @close="store.error = ''"
    />

    <!-- 空状态 -->
    <div v-if="pagination.items.length === 0" class="sw-empty">
      <el-empty :description="emptyDescription" :image-size="76">
        <div class="sw-empty-actions">
          <UiButton v-if="scopeMode === 'custom'" variant="primary" @click="openCustomPicker">
            挑选要监看的设备
          </UiButton>
          <UiButton v-else-if="scopeMode === 'pinned'" @click="switchToAllScope">
            查看全部在线设备
          </UiButton>
          <UiButton v-if="searchQuery" @click="searchQuery = ''">
            清空搜索条件
          </UiButton>
          <UiButton v-if="!showOffline && totalOfflineCount > 0" @click="showOffline = true">
            显示离线设备 ({{ totalOfflineCount }})
          </UiButton>
        </div>
      </el-empty>
    </div>

    <!-- 监控屏幕墙网格 -->
    <div
      v-else
      ref="gridRef"
      class="sw-grid"
      :class="[`layout-${layoutMode}`, { 'fit-cover': fitMode === 'cover' }]"
      :style="gridDynamicStyle"
      @mouseenter="wallHovered = true"
      @mouseleave="wallHovered = false"
    >
      <div
        v-for="device in pagination.items"
        :key="device.id"
        :data-device-id="device.id"
        class="sw-tile"
        :class="{
          offline: !device.online,
          pinned: pinnedSet.has(device.id),
          locked: Boolean(device.lock_screen),
          paused: paused && monitoringActive,
        }"
        @click="openFocusViewer(device.id)"
        @contextmenu.prevent.stop="openTileContextMenu($event, device)"
      >
        <!-- 16:9 监控画面主体 -->
        <div class="sw-stage">
          <LiveScreenFrame
            v-if="tileImageUrl(device.id)"
            class="sw-img"
            :src="tileImageUrl(device.id)"
            :alt="deviceFriendlyName(device)"
            :fit="fitMode"
          />
          <div v-else class="sw-placeholder">
            <el-icon :size="24" class="sw-placeholder-icon"><Monitor /></el-icon>
            <span>{{ tilePlaceholderText(device) }}</span>
          </div>

          <!-- 左上：设备身份浮标 -->
          <div class="sw-overlay-tl" :title="tileTooltip(device)">
            <span class="sw-dot" :class="device.online ? 'on' : 'off'" />
            <span class="sw-title">{{ deviceFriendlyName(device) }}</span>
            <span v-if="device.online && device.headless" class="sw-chip-mini">登录屏</span>
          </div>

          <!-- 右上：状态徽标 + 星标置顶 -->
          <div class="sw-overlay-tr">
            <DeviceStatusBadges
              :device="device"
              class="sw-badges-inline"
            />
            <button
              type="button"
              class="sw-pin-btn"
              :class="{ active: pinnedSet.has(device.id) }"
              :title="pinnedSet.has(device.id) ? '取消置顶关注' : '置顶关注'"
              @click.stop="togglePin(device.id)"
            >
              <el-icon :size="13">
                <StarFilled v-if="pinnedSet.has(device.id)" />
                <Star v-else />
              </el-icon>
            </button>
          </div>

          <!-- 左下：前台应用名 -->
          <div
            v-if="showForeground && device.online && device.foreground_app"
            class="sw-overlay-bl"
            :title="[device.foreground_app, device.foreground_title].filter(Boolean).join(' — ')"
          >
            {{ device.foreground_app }}
          </div>

          <!-- 右下：画面鲜活度 -->
          <div class="sw-overlay-br" :class="{ stale: tileFreshness(device).stale }">
            {{ tileFreshness(device).text }}
          </div>

          <!-- 悬停快捷操作栏 -->
          <div class="sw-hover-bar" @click.stop>
            <button type="button" class="sw-act-btn" title="放大监看" @click="openFocusViewer(device.id)">
              <el-icon :size="14"><ZoomIn /></el-icon>
            </button>
            <button
              v-if="device.online"
              type="button"
              class="sw-act-btn"
              title="高清截图保存"
              @click="quickHiresSnapshot(device)"
            >
              <el-icon :size="14"><Camera /></el-icon>
            </button>
            <button
              v-if="canLock && device.online && !device.headless"
              type="button"
              class="sw-act-btn"
              :class="{ active: device.lock_screen }"
              :title="device.lock_screen ? '解锁屏幕' : '锁定屏幕'"
              @click="toggleDeviceLock(device)"
            >
              <el-icon :size="14">
                <Unlock v-if="device.lock_screen" />
                <Lock v-else />
              </el-icon>
            </button>
            <button
              v-if="canRemoteDesktop && device.online"
              type="button"
              class="sw-act-btn"
              title="远程桌面接管"
              @click="gotoRemoteDesktop(device.id)"
            >
              <el-icon :size="14"><Connection /></el-icon>
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 统一右键菜单（ContextMenu.vue） -->
    <ContextMenu
      v-model="ctxMenu.visible"
      :x="ctxMenu.x"
      :y="ctxMenu.y"
      :items="ctxMenuItems"
      :header="ctxMenu.device ? deviceDisplayName(ctxMenu.device) : undefined"
    />

    <!-- 影院级聚焦放大查看器 -->
    <el-dialog
      v-model="focusDialogVisible"
      class="sw-focus-dialog"
      :fullscreen="isMobile"
      :width="isMobile ? '100%' : 'min(1160px, 92vw)'"
      :show-close="false"
      :close-on-click-modal="true"
      append-to-body
      destroy-on-close
      @closed="onFocusDialogClosed"
    >
      <template #header>
        <div class="sw-focus-header">
          <div class="sw-focus-id">
            <span class="sw-dot" :class="focusDevice?.online ? 'on' : 'off'" />
            <span class="sw-focus-name">{{ focusDevice ? deviceDisplayName(focusDevice) : store.focusDeviceId }}</span>
            <span v-if="focusDevice?.group_name" class="sw-focus-tag">{{ focusDevice.group_name }}</span>
            <span v-if="focusDevice?.ip" class="sw-focus-meta">{{ focusDevice.ip }}</span>
            <span v-if="focusDevice?.online && focusDevice?.headless" class="sw-focus-tag warn">登录屏</span>
          </div>

          <div class="sw-focus-header-right">
            <span v-if="focusFrameMeta" class="sw-focus-meta">{{ focusFrameMeta }}</span>
            <span v-if="filteredDevices.length > 1" class="sw-focus-index">
              {{ focusIndexText }}
            </span>
            <el-button-group v-if="filteredDevices.length > 1" size="small">
              <el-button :icon="ArrowLeft" title="上一台 (←)" @click="stepFocusDevice(-1)" />
              <el-button :icon="ArrowRight" title="下一台 (→)" @click="stepFocusDevice(1)" />
            </el-button-group>
            <el-button size="small" circle :icon="Close" title="关闭 (Esc)" @click="closeFocusViewer" />
          </div>
        </div>
      </template>

      <div class="sw-focus-body">
        <!-- 主实时画面舞台 -->
        <div class="sw-focus-stage">
          <LiveScreenFrame
            v-if="focusImageUrl"
            class="sw-focus-img"
            :src="focusImageUrl"
            :alt="focusDevice ? deviceFriendlyName(focusDevice) : 'screen-focus'"
            fit="contain"
          />
          <div v-else class="sw-focus-placeholder">
            <el-icon :size="36" class="sw-placeholder-icon"><Monitor /></el-icon>
            <span>{{ focusDevice?.online ? '正在拉取高清画面…' : '设备当前离线' }}</span>
          </div>

          <!-- 左右快捷切机浮钮 -->
          <button
            v-if="filteredDevices.length > 1"
            type="button"
            class="sw-nav-arrow left"
            title="上一台 (←)"
            @click="stepFocusDevice(-1)"
          >
            <el-icon :size="20"><ArrowLeft /></el-icon>
          </button>
          <button
            v-if="filteredDevices.length > 1"
            type="button"
            class="sw-nav-arrow right"
            title="下一台 (→)"
            @click="stepFocusDevice(1)"
          >
            <el-icon :size="20"><ArrowRight /></el-icon>
          </button>

          <!-- 前台窗口浮条 -->
          <div
            v-if="focusDevice?.online && focusDevice?.foreground_app"
            class="sw-focus-fg"
          >
            当前窗口：{{ [focusDevice.foreground_app, focusDevice.foreground_title].filter(Boolean).join(' — ') }}
          </div>
        </div>

        <!-- 多显示器切换条（存在多个屏幕时一键实时切换） -->
        <div v-if="focusMonitors.length > 1" class="sw-monitor-strip">
          <span class="sw-monitor-label">切换屏幕：</span>
          <div class="sw-monitor-pills">
            <button
              v-for="m in focusMonitors"
              :key="m.index"
              type="button"
              class="sw-mon-pill"
              :class="{ active: focusMonitorIndex === m.index }"
              @click="switchFocusMonitor(m.index)"
            >
              <span>{{ m.label }}</span>
              <span class="sw-mon-dim">{{ m.width }}×{{ m.height }}</span>
            </button>
          </div>
        </div>

        <!-- 底部快捷管控底坞 -->
        <div class="sw-focus-dock">
          <div class="sw-dock-group">
            <UiButton
              variant="primary"
              size="sm"
              :loading="store.hiresLoading"
              :disabled="!focusDevice?.online"
              @click="captureFocusHires"
            >
              <el-icon><Camera /></el-icon>
              高清截图 (1080p)
            </UiButton>
            <el-button
              size="small"
              :icon="Download"
              :disabled="!focusImageUrl"
              @click="downloadCurrentFocusFrame"
            >
              保存当前帧
            </el-button>
            <el-button
              size="small"
              :icon="Refresh"
              :disabled="!focusDevice?.online"
              @click="refreshFocusStream"
            >
              刷新流
            </el-button>
            <el-button
              size="small"
              :icon="Monitor"
              :loading="focusMonitorsLoading"
              :disabled="!focusDevice?.online"
              @click="loadFocusMonitors(true)"
            >
              检测多屏
            </el-button>
          </div>

          <div class="sw-dock-group">
            <el-button
              v-if="focusDevice"
              size="small"
              :type="pinnedSet.has(focusDevice.id) ? 'warning' : 'default'"
              :plain="pinnedSet.has(focusDevice.id)"
              :icon="pinnedSet.has(focusDevice.id) ? StarFilled : Star"
              @click="togglePin(focusDevice.id)"
            >
              {{ pinnedSet.has(focusDevice.id) ? '已关注' : '置顶关注' }}
            </el-button>
            <el-button
              v-if="canLock && focusDevice && !focusDevice.headless"
              size="small"
              :type="focusDevice.lock_screen ? 'warning' : 'default'"
              :icon="focusDevice.lock_screen ? Unlock : Lock"
              :disabled="!focusDevice.online"
              @click="toggleDeviceLock(focusDevice)"
            >
              {{ focusDevice.lock_screen ? '解锁' : '锁屏' }}
            </el-button>
            <el-button
              v-if="canLock && focusDevice && !focusDevice.headless"
              size="small"
              :type="focusDevice.input_lock ? 'warning' : 'default'"
              :disabled="!focusDevice.online"
              @click="toggleDeviceInputLock(focusDevice)"
            >
              {{ focusDevice.input_lock ? '解锁键鼠' : '锁键鼠' }}
            </el-button>
            <el-button
              v-if="canMessage && focusDevice && !focusDevice.headless"
              size="small"
              :icon="ChatDotRound"
              :disabled="!focusDevice.online"
              @click="openQuickMessage(focusDevice)"
            >
              发提醒
            </el-button>
            <el-button
              v-if="canRemoteDesktop && focusDevice"
              size="small"
              type="primary"
              plain
              :icon="Connection"
              :disabled="!focusDevice.online"
              @click="gotoRemoteDesktop(focusDevice.id)"
            >
              远程桌面
            </el-button>
            <el-button
              v-if="canProcess && focusDevice && !focusDevice.headless"
              size="small"
              :disabled="!focusDevice.online"
              @click="gotoProcesses(focusDevice.id)"
            >
              进程
            </el-button>
          </div>
        </div>
      </div>
    </el-dialog>

    <!-- 高清 1080p 快照独立预览与下载弹窗（绝不覆盖实时流画面） -->
    <el-dialog
      v-model="hiresDialogVisible"
      :title="hiresDialogTitle"
      :width="isMobile ? '96%' : 'min(1040px, 88vw)'"
      append-to-body
      destroy-on-close
    >
      <div v-if="hiresPreviewFrame" class="sw-hires-wrap">
        <img
          :src="hiresPreviewFrame.image_data_url"
          class="sw-hires-img"
          alt="hires-snapshot"
        />
      </div>
      <template #footer>
        <div class="sw-hires-footer">
          <span v-if="hiresPreviewFrame?.captured_at" class="sw-focus-meta">
            采集时间：{{ hiresPreviewFrame.captured_at }}
          </span>
          <div class="sw-dock-group">
            <el-button @click="hiresDialogVisible = false">关闭</el-button>
            <el-button type="primary" :icon="Download" :disabled="!hiresPreviewFrame" @click="downloadHiresFrame">
              下载高清图
            </el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 指定设备挑选弹窗 -->
    <el-dialog
      v-model="customPickerVisible"
      title="挑选要监看的设备"
      :width="isMobile ? '94%' : '520px'"
      append-to-body
    >
      <div class="sw-picker">
        <div class="sw-picker-bar">
          <el-input
            v-model="pickerSearch"
            size="small"
            placeholder="搜索学生 / 计算机名 / IP"
            clearable
            :prefix-icon="Search"
          />
          <el-select
            v-model="pickerGroupId"
            size="small"
            style="width: 140px"
            placeholder="全部班级"
          >
            <el-option label="全部班级" value="all" />
            <el-option
              v-for="g in groupsStore.groups"
              :key="g.id"
              :label="g.name"
              :value="g.id"
            />
          </el-select>
        </div>
        <div class="sw-picker-quick">
          <el-button size="small" @click="pickerSelectFilteredOnline">选当前在线</el-button>
          <el-button size="small" @click="pickerSelectFilteredAll">全选当前</el-button>
          <el-button
            v-if="devicesStore.selectedIds.length > 0"
            size="small"
            @click="pickerImportDashboardSelected"
          >
            导入仪表盘已选 ({{ devicesStore.selectedIds.length }})
          </el-button>
          <el-button size="small" @click="pickerDraftIds = []">清空</el-button>
        </div>
        <div class="sw-picker-list">
          <div
            v-for="d in pickerFilteredDevices"
            :key="d.id"
            class="sw-picker-item"
            :class="{ selected: pickerDraftSet.has(d.id) }"
            @click="togglePickerDraft(d.id)"
          >
            <el-checkbox :model-value="pickerDraftSet.has(d.id)" @click.stop @change="togglePickerDraft(d.id)" />
            <span class="sw-dot" :class="d.online ? 'on' : 'off'" />
            <span class="sw-picker-name">{{ deviceDisplayName(d) }}</span>
            <span v-if="d.group_name" class="sw-picker-group">{{ d.group_name }}</span>
          </div>
          <el-empty v-if="pickerFilteredDevices.length === 0" description="没有匹配的设备" :image-size="56" />
        </div>
      </div>
      <template #footer>
        <div class="sw-hires-footer">
          <span class="sw-focus-meta">已挑选 {{ pickerDraftIds.length }} 台设备</span>
          <div class="sw-dock-group">
            <el-button @click="customPickerVisible = false">取消</el-button>
            <el-button type="primary" @click="confirmCustomPicker">确定监看</el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 快速课堂提醒弹窗 -->
    <el-dialog
      v-model="quickMsgVisible"
      :title="quickMsgDevice ? `发提醒给 ${deviceFriendlyName(quickMsgDevice)}` : '发送提醒'"
      :width="isMobile ? '94%' : '420px'"
      append-to-body
    >
      <el-input
        v-model="quickMsgContent"
        type="textarea"
        :rows="3"
        maxlength="500"
        show-word-limit
        placeholder="输入要提醒该学生的内容，例如：请专心完成课堂练习"
        @keydown.ctrl.enter="submitQuickMessage"
      />
      <template #footer>
        <el-button @click="quickMsgVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="quickMsgSending"
          :disabled="!quickMsgContent.trim()"
          @click="submitQuickMessage"
        >
          发送提醒
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'ScreenWatch' })

import { ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  Search, ArrowLeft, ArrowRight, Timer, Setting, VideoPlay, VideoPause,
  FullScreen, Monitor, Star, StarFilled, ZoomIn, Camera, Lock, Unlock,
  Connection, Close, Download, Refresh, ChatDotRound,
} from '@element-plus/icons-vue'
import { useDevicesStore, type Device } from '@/stores/devices'
import { useGroupsStore } from '@/stores/groups'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import { useScreenwatchStore, type ScreenwatchFrame } from '@/stores/screenwatch'
import { useLicenseStore } from '@/stores/license'
import { useAuthStore } from '@/stores/auth'
import { deviceDisplayName, deviceFriendlyName } from '@/api/devices'
import { lockScreens, unlockScreens, lockInput, unlockInput } from '@/api/classroom'
import { sendMessage } from '@/api/message'
import type { MonitorInfo } from '@/api/screenwatch'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import {
  WALL_LAYOUTS,
  FOCUS_STREAM_PARAMS,
  CUSTOM_RESOLUTION_PRESETS,
  resolveWallStreamParams,
  filterAndSortWallDevices,
  paginateWallDevices,
  formatFrameFreshness,
  adjacentDeviceId,
  type WallLayoutMode,
  type QualityMode,
  type WallScopeMode,
  type WallStreamParams,
} from '@/utils/screenwatchWall'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import DeviceStatusBadges from '@/components/dashboard/DeviceStatusBadges.vue'
import LiveScreenFrame from '@/components/screenwatch/LiveScreenFrame.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiSegmented from '@/components/ui/UiSegmented.vue'

const route = useRoute()
const router = useRouter()
const devicesStore = useDevicesStore()
const groupsStore = useGroupsStore()
const adminWs = useAdminWebSocketStore()
const store = useScreenwatchStore()
const licenseStore = useLicenseStore()
const authStore = useAuthStore()
const isMobile = useIsMobile(900)

// ── 权限门控（license ∩ user_features） ──
function canFeature(key: string): boolean {
  return licenseStore.hasFeature(key) && authStore.hasFeature(key)
}
const canLock = computed(() => canFeature('classroom.lock'))
const canRemoteDesktop = computed(() => canFeature('remotedesktop'))
const canMessage = computed(() => canFeature('message'))
const canProcess = computed(() => canFeature('classroom.process'))

// ── 本地持久化偏好 ──
const PREFS_KEY = 'screenwatch_wall_prefs_v1'
interface WallPrefs {
  layoutMode?: WallLayoutMode
  qualityMode?: QualityMode
  customResKey?: string
  customFps?: number
  customQuality?: number
  showOffline?: boolean
  showForeground?: boolean
  pinAcrossPages?: boolean
  fitMode?: 'contain' | 'cover'
  patrolIntervalSec?: number
  pinnedIds?: string[]
  customDeviceIds?: string[]
}

function loadPrefs(): WallPrefs {
  try {
    const raw = localStorage.getItem(PREFS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

const initPrefs = loadPrefs()

// ── 监控墙状态 ──
const wallRootRef = ref<HTMLElement | null>(null)
const gridRef = ref<HTMLElement | null>(null)

const monitoringActive = ref(true)
const paused = ref(false)
const frozenFrames = ref<Record<string, string>>({})
const isFullscreen = ref(false)
const pseudoFullscreen = ref(false)
const ownedNativeFullscreen = ref(false)
const wallHovered = ref(false)
let isMounted = false
let isUnmounted = false

const scopeMode = ref<WallScopeMode>('all')
const selectedGroupId = ref<number | null>(null)
const searchQuery = ref('')
const showOffline = ref(Boolean(initPrefs.showOffline ?? false))
const showForeground = ref(Boolean(initPrefs.showForeground ?? true))
const pinAcrossPages = ref(Boolean(initPrefs.pinAcrossPages ?? true))
const fitMode = ref<'contain' | 'cover'>(initPrefs.fitMode === 'cover' ? 'cover' : 'contain')

const layoutMode = ref<WallLayoutMode>(
  initPrefs.layoutMode && initPrefs.layoutMode in WALL_LAYOUTS ? initPrefs.layoutMode : '4x4',
)
const qualityMode = ref<QualityMode>(
  initPrefs.qualityMode && ['auto', 'eco', 'standard', 'hd', 'custom'].includes(initPrefs.qualityMode)
    ? initPrefs.qualityMode
    : 'auto',
)
const customResKey = ref<string>(
  CUSTOM_RESOLUTION_PRESETS.some(p => p.key === initPrefs.customResKey)
    ? String(initPrefs.customResKey)
    : '640x360',
)
const customFps = ref<number>(Number(initPrefs.customFps) || 1.5)
const customQuality = ref<number>(Number(initPrefs.customQuality) || 55)

const pinnedIds = ref<string[]>(Array.isArray(initPrefs.pinnedIds) ? initPrefs.pinnedIds.map(String) : [])
const customDeviceIds = ref<string[]>(
  Array.isArray(initPrefs.customDeviceIds) ? initPrefs.customDeviceIds.map(String) : [],
)

const currentPage = ref(1)
const patrolIntervalSec = ref<number>(Number(initPrefs.patrolIntervalSec) || 0)
const patrolCountdown = ref<number>(0)

// 单机显示器偏好记忆（deviceId -> monitor_index）
const monitorIndexByDevice = reactive<Record<string, number>>({})
// 记录每台设备当前已下发的参数签名，便于热更新画质/切屏而不重复下发
const appliedStreamSig = new Map<string, string>()

// 定时刷新鲜活度文案（每 2 秒触发一次，避免大量单卡片 timer）
const nowTick = ref(Date.now())
let nowTicker: ReturnType<typeof setInterval> | null = null
let patrolTicker: ReturnType<typeof setInterval> | null = null

// ── 选项常量 ──
const layoutOptions = [
  { value: '2x2', label: '2×2' },
  { value: '3x3', label: '3×3' },
  { value: '4x4', label: '4×4' },
  { value: '5x5', label: '5×5' },
  { value: 'auto', label: '滚动' },
]

const qualityOptions = [
  { value: 'auto', label: '自动' },
  { value: 'eco', label: '省流' },
  { value: 'standard', label: '标准' },
  { value: 'hd', label: '高清' },
  { value: 'custom', label: '自定义' },
]

// ── 偏好持久化 ──
function persistPrefs() {
  try {
    const data: WallPrefs = {
      layoutMode: layoutMode.value,
      qualityMode: qualityMode.value,
      customResKey: customResKey.value,
      customFps: customFps.value,
      customQuality: customQuality.value,
      showOffline: showOffline.value,
      showForeground: showForeground.value,
      pinAcrossPages: pinAcrossPages.value,
      fitMode: fitMode.value,
      patrolIntervalSec: patrolIntervalSec.value,
      pinnedIds: pinnedIds.value,
      customDeviceIds: customDeviceIds.value,
    }
    localStorage.setItem(PREFS_KEY, JSON.stringify(data))
  } catch {
    // ignore storage quota errors
  }
}

watch(
  [
    layoutMode, qualityMode, customResKey, customFps, customQuality,
    showOffline, showForeground, pinAcrossPages, fitMode,
    patrolIntervalSec, pinnedIds, customDeviceIds,
  ],
  persistPrefs,
  { deep: true },
)

// ── 计算属性 ──
const pinnedSet = computed(() => new Set(pinnedIds.value))
const customDeviceSet = computed(() => new Set(customDeviceIds.value))

const scopeSelectValue = computed({
  get(): string {
    if (scopeMode.value === 'group' && selectedGroupId.value !== null) {
      return `group:${selectedGroupId.value}`
    }
    return scopeMode.value
  },
  set(v: string) {
    if (v.startsWith('group:')) {
      scopeMode.value = 'group'
      selectedGroupId.value = Number(v.slice(6)) || null
    } else {
      scopeMode.value = v as WallScopeMode
      selectedGroupId.value = null
    }
  },
})

const groupScopeOptions = computed(() => {
  const counts = new Map<number, { online: number; total: number }>()
  for (const d of devicesStore.devices) {
    if (d.group_id == null) continue
    const cur = counts.get(d.group_id) || { online: 0, total: 0 }
    cur.total += 1
    if (d.online) cur.online += 1
    counts.set(d.group_id, cur)
  }
  return groupsStore.groups.map(g => {
    const stat = counts.get(g.id) || { online: 0, total: 0 }
    return { id: g.id, name: g.name, online: stat.online, total: stat.total }
  })
})

const checkedInOnlineCount = computed(() => {
  const set = devicesStore.checkedInDeviceIdSet
  let n = 0
  for (const d of devicesStore.devices) {
    if (d.online && set.has(d.id)) n += 1
  }
  return n
})

const totalOfflineCount = computed(() =>
  devicesStore.devices.filter(d => !d.online).length,
)

const filteredDevices = computed(() =>
  filterAndSortWallDevices(devicesStore.devices, {
    scopeMode: scopeMode.value,
    groupId: selectedGroupId.value,
    checkedInIds: devicesStore.checkedInDeviceIdSet,
    customDeviceIds: customDeviceSet.value,
    pinnedIds: pinnedSet.value,
    showOffline: showOffline.value,
    search: searchQuery.value,
  }),
)

const pagination = computed(() =>
  paginateWallDevices(
    filteredDevices.value,
    layoutMode.value,
    currentPage.value,
    pinnedSet.value,
    pinAcrossPages.value,
  ),
)

watch(() => pagination.value.page, (p) => {
  if (currentPage.value !== p) currentPage.value = p
})

const resolvedParams = computed<WallStreamParams>(() => {
  const preset = CUSTOM_RESOLUTION_PRESETS.find(p => p.key === customResKey.value) ?? CUSTOM_RESOLUTION_PRESETS[2]
  return resolveWallStreamParams(qualityMode.value, layoutMode.value, {
    fps: customFps.value,
    max_width: preset.width,
    max_height: preset.height,
    quality: customQuality.value,
    monitor_index: 0,
  })
})

const activeQualityBadge = computed(() => {
  const map: Record<QualityMode, string> = {
    auto: '自动画质',
    eco: '省流',
    standard: '标准',
    hd: '高清',
    custom: '自定义',
  }
  return map[qualityMode.value]
})

const patrolLabel = computed(() => {
  if (patrolIntervalSec.value <= 0) return '轮巡'
  return `${patrolCountdown.value || patrolIntervalSec.value}s`
})

const onlineInScopeCount = computed(() =>
  filteredDevices.value.filter(d => d.online).length,
)

const statusPillClass = computed(() => {
  if (!monitoringActive.value) return 'idle'
  if (paused.value) return 'paused'
  if (store.streaming && !store.wsConnected) return 'reconnecting'
  if (store.streamingCount > 0) return 'live'
  return 'idle'
})

const statusPillText = computed(() => {
  if (!monitoringActive.value) return '已停止'
  if (paused.value) return '画面已暂停'
  if (store.streaming && !store.wsConnected) return '通道重连中…'
  if (onlineInScopeCount.value === 0) return '等待设备上线'
  return `${store.streamingCount} 路推流 · ${onlineInScopeCount.value} 台在线`
})

const statusPillTooltip = computed(() => {
  const p = resolvedParams.value
  return `当前参数：${p.max_width}×${p.max_height} @ ${p.fps}fps Q${p.quality} · 通道${store.wsConnected ? '已连接' : '未连接'}`
})

const gridDynamicStyle = computed(() => {
  const spec = WALL_LAYOUTS[layoutMode.value]
  if (!spec || spec.cols <= 0 || isMobile.value) return {}
  return { '--sw-cols': String(spec.cols) } as Record<string, string>
})

const emptyDescription = computed(() => {
  if (searchQuery.value.trim()) return `没有匹配「${searchQuery.value.trim()}」的设备`
  if (scopeMode.value === 'custom' && customDeviceIds.value.length === 0) {
    return '尚未挑选要监看的设备，点击下方按钮选择特定机器组成屏幕墙'
  }
  if (scopeMode.value === 'pinned' && pinnedIds.value.length === 0) {
    return '暂无星标关注设备，可在屏幕卡片右上角点击星标置顶重点机位'
  }
  if (scopeMode.value === 'checked_in') {
    return '当前没有已签到的在线学生设备'
  }
  if (!showOffline.value && totalOfflineCount.value > 0) {
    return '当前范围内暂无在线设备，设备上线后将自动出现在屏幕墙'
  }
  return '暂无可监看的设备'
})

// ── 卡片渲染辅助 ──
function tileImageUrl(deviceId: string): string {
  if (paused.value && frozenFrames.value[deviceId]) {
    return frozenFrames.value[deviceId]
  }
  return store.frames[deviceId]?.image_data_url || ''
}

function tilePlaceholderText(device: Device): string {
  if (!device.online) return '设备离线'
  if (!monitoringActive.value) return '监看已停止'
  if (paused.value) return '画面已暂停'
  return '正在连接画面…'
}

function tileTooltip(device: Device): string {
  const parts = [deviceDisplayName(device)]
  if (device.group_name) parts.push(`班级：${device.group_name}`)
  if (device.ip) parts.push(`IP：${device.ip}`)
  const f = store.frames[device.id]
  if (f?.width && f?.height) parts.push(`分辨率：${f.width}×${f.height}`)
  return parts.join('\n')
}

function tileFreshness(device: Device): { text: string; stale: boolean } {
  if (!device.online) return { text: '离线', stale: true }
  if (paused.value) return { text: '已冻结', stale: false }
  const f = store.frames[device.id]
  if (!f) return { text: monitoringActive.value ? '等待中' : '未推流', stale: false }
  return formatFrameFreshness(f.received_at, f.captured_at, nowTick.value)
}

// ── 视口可见区按需推流（滚动模式） + 精准推流对齐引擎 ──
const visibleIds = ref<Set<string>>(new Set())
let frameObserver: IntersectionObserver | null = null
let reconcileTimer: ReturnType<typeof setTimeout> | null = null
const reconcileGuard = createLatestRequest()

function streamParamSig(p: WallStreamParams): string {
  return `${p.max_width}x${p.max_height}@${p.fps}:q${p.quality}:m${p.monitor_index}`
}

function setupFrameObserver() {
  if (isUnmounted) return
  if (layoutMode.value !== 'auto') {
    if (frameObserver) {
      frameObserver.disconnect()
      frameObserver = null
    }
    if (visibleIds.value.size > 0) {
      visibleIds.value = new Set()
    }
    return
  }
  const currentSet = new Set(pagination.value.items.map(d => d.id))
  if (typeof IntersectionObserver === 'undefined') {
    visibleIds.value = new Set(pagination.value.items.filter(d => d.online).map(d => d.id))
    return
  }
  // 裁剪掉已不在当前筛选结果中的旧设备 ID，避免观察器首拍前 desiredWallDeviceIds 过滤成空
  const pruned = new Set<string>()
  for (const id of visibleIds.value) {
    if (currentSet.has(id)) pruned.add(id)
  }
  visibleIds.value = pruned

  if (!frameObserver) {
    frameObserver = new IntersectionObserver((entries) => {
      if (isUnmounted) return
      const next = new Set(visibleIds.value)
      for (const e of entries) {
        const id = (e.target as HTMLElement).dataset.deviceId
        if (!id) continue
        if (e.isIntersecting) next.add(id)
        else next.delete(id)
      }
      visibleIds.value = next
      scheduleReconcile(180)
    }, { root: null, rootMargin: '120px', threshold: 0 })
  }
  frameObserver.disconnect()
  const root = gridRef.value
  if (!root) return
  root.querySelectorAll<HTMLElement>('.sw-tile[data-device-id]').forEach(el => frameObserver!.observe(el))
}

function desiredWallDeviceIds(): string[] {
  const pageOnline = pagination.value.items.filter(d => d.online).map(d => d.id)
  if (layoutMode.value !== 'auto') {
    return pageOnline
  }
  if (visibleIds.value.size > 0) {
    return pageOnline.filter(id => visibleIds.value.has(id))
  }
  // 观察器首拍尚未回报前先推前 16 台在线设备，确保秒出画面
  return pageOnline.slice(0, 16)
}

async function reconcileStreaming(forceRestartIds?: string[]) {
  if (isUnmounted) return
  // 清理待执行的低优先级防抖任务，避免后续抢占当前带有 forceRestartIds 的对齐操作
  if (reconcileTimer) {
    clearTimeout(reconcileTimer)
    reconcileTimer = null
  }
  const token = reconcileGuard.next()
  const forceSet = new Set(forceRestartIds || [])

  if (!monitoringActive.value || paused.value) {
    appliedStreamSig.clear()
    if (store.streamingDeviceIds.length > 0 || store.streaming) {
      await store.stopStreaming()
    }
    return
  }

  // 聚焦模式由单机高清流独占，释放背景全部带宽
  const fid = store.focusDeviceId
  if (fid) {
    const dev = devicesStore.devices.find(d => d.id === fid)
    const others = store.streamingDeviceIds.filter(id => id !== fid)
    if (others.length > 0) {
      for (const id of others) appliedStreamSig.delete(id)
      await store.stopSpecific(others)
      if (!reconcileGuard.isCurrent(token)) return
    }
    if (dev?.online) {
      if (!store.frames[fid]) {
        void store.loadCachedFrames([fid])
      }
      const monIdx = monitorIndexByDevice[fid] ?? 0
      const focusParams: WallStreamParams = { ...FOCUS_STREAM_PARAMS, monitor_index: monIdx }
      const sig = streamParamSig(focusParams)
      if (forceSet.has(fid) || !store.streamingDeviceIds.includes(fid) || appliedStreamSig.get(fid) !== sig) {
        appliedStreamSig.set(fid, sig)
        await store.streamSpecific([fid], focusParams)
      }
    }
    return
  }

  // 普通屏幕墙模式：只推当前页（或滚动模式下视口内）在线设备
  const desired = desiredWallDeviceIds()
  const desiredSet = new Set(desired)
  const cur = [...store.streamingDeviceIds]

  const toStop = cur.filter(id => !desiredSet.has(id))
  if (toStop.length > 0) {
    for (const id of toStop) appliedStreamSig.delete(id)
    await store.stopSpecific(toStop)
    if (!reconcileGuard.isCurrent(token)) return
  }

  if (desired.length === 0) return

  // 首次对尚未有本地帧的目标加载服务端缓存，秒显画面
  const missingFrameIds = desired.filter(id => !store.frames[id])
  if (missingFrameIds.length > 0) {
    void store.loadCachedFrames(missingFrameIds)
  }

  // 按目标参数分组批量下发（兼顾部分设备设置了独立 monitor_index 的场景）
  const baseParams = resolvedParams.value
  const buckets = new Map<string, { params: WallStreamParams; ids: string[] }>()
  for (const id of desired) {
    const monIdx = monitorIndexByDevice[id] ?? baseParams.monitor_index
    const p: WallStreamParams = { ...baseParams, monitor_index: monIdx }
    const sig = streamParamSig(p)
    const alreadyStreaming = store.streamingDeviceIds.includes(id)
    if (!forceSet.has(id) && alreadyStreaming && appliedStreamSig.get(id) === sig) {
      continue
    }
    appliedStreamSig.set(id, sig)
    const bucket = buckets.get(sig)
    if (bucket) bucket.ids.push(id)
    else buckets.set(sig, { params: p, ids: [id] })
  }

  for (const bucket of buckets.values()) {
    if (!reconcileGuard.isCurrent(token)) return
    await store.streamSpecific(bucket.ids, bucket.params)
  }
}

function scheduleReconcile(delay = 180, forceRestartIds?: string[]) {
  if (reconcileTimer) clearTimeout(reconcileTimer)
  reconcileTimer = setTimeout(() => {
    reconcileTimer = null
    void reconcileStreaming(forceRestartIds)
  }, delay)
}

// 监听当前页设备、画质参数、监看状态变化 → 自动平滑对齐推流
watch(
  () => pagination.value.items.map(d => `${d.id}:${d.online}`).join(','),
  () => {
    if (pagination.value.items.length === 0) {
      wallHovered.value = false
    }
    if (!isMounted || isUnmounted) return
    void nextTick(() => {
      if (isUnmounted) return
      setupFrameObserver()
      scheduleReconcile(120)
    })
  },
)

watch(
  () => streamParamSig(resolvedParams.value),
  () => {
    store.streamFps = resolvedParams.value.fps
    store.streamWidth = resolvedParams.value.max_width
    store.streamHeight = resolvedParams.value.max_height
    store.streamQuality = resolvedParams.value.quality
    if (isMounted && !isUnmounted) {
      scheduleReconcile(220)
    }
  },
  { immediate: true },
)

watch(layoutMode, () => {
  currentPage.value = 1
  if (!isMounted || isUnmounted) return
  void nextTick(() => {
    if (isUnmounted) return
    setupFrameObserver()
    scheduleReconcile(120)
  })
})

// ── 范围与分页操作 ──
function onScopeSelectChange(val: string) {
  currentPage.value = 1
  if (val === 'custom' && customDeviceIds.value.length === 0) {
    openCustomPicker()
  }
}

function switchToAllScope() {
  scopeMode.value = 'all'
  selectedGroupId.value = null
  currentPage.value = 1
}

function stepPage(delta: -1 | 1) {
  const total = pagination.value.totalPages
  if (total <= 1) return
  currentPage.value = ((pagination.value.page - 1 + delta + total) % total) + 1
  if (patrolIntervalSec.value > 0) {
    patrolCountdown.value = patrolIntervalSec.value
  }
}

function onPatrolIntervalCommand(sec: number) {
  patrolIntervalSec.value = Number(sec) || 0
  patrolCountdown.value = patrolIntervalSec.value
}

function togglePin(deviceId: string) {
  const idx = pinnedIds.value.indexOf(deviceId)
  if (idx >= 0) {
    pinnedIds.value = pinnedIds.value.filter(id => id !== deviceId)
  } else {
    pinnedIds.value = [...pinnedIds.value, deviceId]
  }
}

// ── 暂停冻结（将当前已渲染的 blob 画面安全冻结为 dataURL，停流不裂图） ──
function snapshotCurrentTiles(): Record<string, string> {
  const out: Record<string, string> = {}
  const root = gridRef.value
  for (const d of pagination.value.items) {
    const f = store.frames[d.id]
    if (!f?.image_data_url) continue
    if (f.image_data_url.startsWith('data:')) {
      out[d.id] = f.image_data_url
      continue
    }
    const safeId = typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
      ? CSS.escape(d.id)
      : d.id.replace(/["\\]/g, '\\$&')
    const imgEl =
      root?.querySelector<HTMLImageElement>(`.sw-tile[data-device-id="${safeId}"] img.lsf-layer.active`) ||
      root?.querySelector<HTMLImageElement>(`.sw-tile[data-device-id="${safeId}"] img.lsf-layer`)
    if (imgEl && imgEl.complete && imgEl.naturalWidth > 0) {
      try {
        const canvas = document.createElement('canvas')
        canvas.width = imgEl.naturalWidth
        canvas.height = imgEl.naturalHeight
        const ctx = canvas.getContext('2d')
        if (ctx) {
          ctx.drawImage(imgEl, 0, 0)
          out[d.id] = canvas.toDataURL('image/jpeg', 0.9)
        }
      } catch {
        // ignore canvas errors
      }
    }
  }
  return out
}

async function togglePause() {
  if (!monitoringActive.value) return
  if (!paused.value) {
    frozenFrames.value = snapshotCurrentTiles()
    paused.value = true
    await reconcileStreaming()
  } else {
    paused.value = false
    frozenFrames.value = {}
    await reconcileStreaming()
  }
}

async function startMonitoring() {
  paused.value = false
  frozenFrames.value = {}
  monitoringActive.value = true
  await reconcileStreaming()
}

async function stopMonitoring() {
  paused.value = false
  frozenFrames.value = {}
  monitoringActive.value = false
  appliedStreamSig.clear()
  await store.stopStreaming()
}

// ── 全屏监控墙（对文档根节点进入原生全屏，确保 Teleport 到 body 的弹窗/右键菜单/下拉层不被 top-layer 遮挡） ──
async function toggleFullscreen() {
  const docEl = document.documentElement
  if (isFullscreen.value) {
    if (ownedNativeFullscreen.value && document.fullscreenElement === docEl && document.exitFullscreen) {
      try { await document.exitFullscreen() } catch { /* ignore */ }
    }
    ownedNativeFullscreen.value = false
    pseudoFullscreen.value = false
    isFullscreen.value = false
    return
  }
  if (docEl && docEl.requestFullscreen && !document.fullscreenElement) {
    try {
      await docEl.requestFullscreen()
      ownedNativeFullscreen.value = true
      pseudoFullscreen.value = false
      isFullscreen.value = true
      return
    } catch {
      // 浏览器策略受限时优雅回退到沉浸式伪全屏
    }
  }
  ownedNativeFullscreen.value = false
  pseudoFullscreen.value = true
  isFullscreen.value = true
}

function onFullscreenChange() {
  if (!ownedNativeFullscreen.value) return
  const active = document.fullscreenElement === document.documentElement
  if (!active) {
    ownedNativeFullscreen.value = false
    if (!pseudoFullscreen.value) {
      isFullscreen.value = false
    }
  }
}

// ── 聚焦放大查看器 ──
const focusMonitors = ref<MonitorInfo[]>([])
const focusMonitorsLoading = ref(false)
const monitorsGuard = createLatestRequest()

const focusDialogVisible = computed({
  get: () => store.focusDeviceId !== null,
  set: (val: boolean) => {
    if (!val) closeFocusViewer()
  },
})

const focusDevice = computed<Device | null>(() => {
  if (!store.focusDeviceId) return null
  return devicesStore.devices.find(d => d.id === store.focusDeviceId) || null
})

const focusMonitorIndex = computed(() => {
  const id = store.focusDeviceId
  if (!id) return 0
  return monitorIndexByDevice[id] ?? 0
})

const focusImageUrl = computed(() => {
  const id = store.focusDeviceId
  if (!id) return ''
  return store.frames[id]?.image_data_url || frozenFrames.value[id] || ''
})

const focusFrameMeta = computed(() => {
  const id = store.focusDeviceId
  if (!id) return ''
  const f = store.frames[id]
  if (!f) return ''
  const parts: string[] = []
  if (f.width && f.height) parts.push(`${f.width}×${f.height}`)
  const fresh = formatFrameFreshness(f.received_at, f.captured_at, nowTick.value)
  if (fresh.text && fresh.text !== '-') parts.push(fresh.text)
  return parts.join(' · ')
})

const focusIndexText = computed(() => {
  if (!store.focusDeviceId || filteredDevices.value.length === 0) return ''
  const idx = filteredDevices.value.findIndex(d => d.id === store.focusDeviceId)
  if (idx < 0) return ''
  return `${idx + 1} / ${filteredDevices.value.length}`
})

async function openFocusViewer(deviceId: string) {
  monitorsGuard.invalidate()
  focusMonitors.value = []
  if (!monitoringActive.value) {
    monitoringActive.value = true
  }
  if (paused.value) {
    paused.value = false
    frozenFrames.value = {}
  }
  store.openFocus(deviceId)
  await reconcileStreaming()
  void loadFocusMonitors(false)
}

function closeFocusViewer() {
  monitorsGuard.invalidate()
  focusMonitors.value = []
  store.closeFocus()
  scheduleReconcile(60)
}

function onFocusDialogClosed() {
  if (store.focusDeviceId !== null) {
    closeFocusViewer()
  }
}

async function stepFocusDevice(delta: -1 | 1) {
  const nextId = adjacentDeviceId(filteredDevices.value, store.focusDeviceId, delta)
  if (!nextId || nextId === store.focusDeviceId) return
  await openFocusViewer(nextId)
}

async function loadFocusMonitors(notifyEmpty: boolean) {
  const deviceId = store.focusDeviceId
  if (!deviceId || !focusDevice.value?.online) return
  const token = monitorsGuard.next()
  focusMonitorsLoading.value = true
  try {
    const list = await store.fetchMonitors(deviceId)
    if (!monitorsGuard.isCurrent(token) || store.focusDeviceId !== deviceId) return
    focusMonitors.value = list
    if (notifyEmpty) {
      if (list.length <= 1) ElMessage.info('该设备仅检测到 1 个显示器')
      else ElMessage.success(`检测到 ${list.length - 1} 个物理显示器，可直接点击上方胶囊切换`)
    }
  } finally {
    if (monitorsGuard.isCurrent(token)) {
      focusMonitorsLoading.value = false
    }
  }
}

async function switchFocusMonitor(monIdx: number) {
  const deviceId = store.focusDeviceId
  if (!deviceId) return
  monitorIndexByDevice[deviceId] = monIdx
  await reconcileStreaming([deviceId])
}

async function refreshFocusStream() {
  const deviceId = store.focusDeviceId
  if (!deviceId) return
  await reconcileStreaming([deviceId])
  ElMessage.success('已重新请求高清画面')
}

// ── 高清 1080p 快照独立弹窗与下载 ──
const hiresDialogVisible = ref(false)
const hiresPreviewFrame = ref<ScreenwatchFrame | null>(null)
const hiresPreviewDeviceName = ref('')

const hiresDialogTitle = computed(() => {
  const f = hiresPreviewFrame.value
  const dims = f?.width && f?.height ? ` · ${f.width}×${f.height}` : ''
  return `高清截图${hiresPreviewDeviceName.value ? ` · ${hiresPreviewDeviceName.value}` : ''}${dims}`
})

async function requestAndShowHires(device: Device) {
  if (!device.online) {
    ElMessage.warning('设备当前离线')
    return
  }
  const monIdx = monitorIndexByDevice[device.id] ?? 0
  const frame = await store.fetchHires(device.id, {
    max_width: 1920,
    max_height: 1080,
    quality: 85,
    monitor_index: monIdx,
  })
  if (!frame) {
    ElMessage.warning('未获取到高清截图，请稍后重试')
    return
  }
  hiresPreviewFrame.value = frame
  hiresPreviewDeviceName.value = deviceFriendlyName(device)
  hiresDialogVisible.value = true
}

async function captureFocusHires() {
  if (focusDevice.value) {
    await requestAndShowHires(focusDevice.value)
  }
}

async function quickHiresSnapshot(device: Device) {
  await requestAndShowHires(device)
}

function triggerImageDownload(url: string, nameBase: string, ts?: string) {
  const safeName = nameBase.replace(/[\\/:*?"<>|\s]+/g, '_') || 'screen'
  const safeTs = (ts || new Date().toISOString().slice(0, 19)).replace(/[\\/:*?"<>|.\s]+/g, '-')
  const a = document.createElement('a')
  a.href = url
  a.download = `screenwatch_${safeName}_${safeTs}.jpg`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

function downloadHiresFrame() {
  const f = hiresPreviewFrame.value
  if (!f?.image_data_url) return
  triggerImageDownload(f.image_data_url, hiresPreviewDeviceName.value, f.captured_at)
}

function downloadCurrentFocusFrame() {
  const url = focusImageUrl.value
  if (!url) return
  const name = focusDevice.value ? deviceFriendlyName(focusDevice.value) : (store.focusDeviceId || 'device')
  const f = store.focusDeviceId ? store.frames[store.focusDeviceId] : null
  triggerImageDownload(url, name, f?.captured_at)
}

// ── 快捷管控操作 ──
async function toggleDeviceLock(device: Device) {
  if (!canLock.value || !device.online || device.headless) return
  try {
    if (device.lock_screen) {
      await unlockScreens([device.id])
      device.lock_screen = false
      ElMessage.success(`已解锁 ${deviceFriendlyName(device)}`)
    } else {
      await lockScreens([device.id])
      device.lock_screen = true
      ElMessage.success(`已锁屏 ${deviceFriendlyName(device)}`)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '操作失败')
  }
}

async function toggleDeviceInputLock(device: Device) {
  if (!canLock.value || !device.online || device.headless) return
  try {
    if (device.input_lock) {
      await unlockInput([device.id])
      device.input_lock = false
      ElMessage.success(`已解锁键鼠 ${deviceFriendlyName(device)}`)
    } else {
      await lockInput([device.id])
      device.input_lock = true
      ElMessage.success(`已锁定键鼠 ${deviceFriendlyName(device)}`)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '操作失败')
  }
}

function gotoRemoteDesktop(deviceId: string) {
  if (!canRemoteDesktop.value) return
  void router.push({ path: '/remote-desktop', query: { device: deviceId, autoconnect: '1' } })
}

function gotoProcesses(deviceId: string) {
  if (!canProcess.value) return
  void router.push({ path: '/app-policy/processes', query: { device: deviceId } })
}

// ── 快速提醒消息弹窗 ──
const quickMsgVisible = ref(false)
const quickMsgDevice = ref<Device | null>(null)
const quickMsgContent = ref('')
const quickMsgSending = ref(false)

function openQuickMessage(device: Device) {
  if (!canMessage.value) return
  quickMsgDevice.value = device
  quickMsgContent.value = ''
  quickMsgVisible.value = true
}

async function submitQuickMessage() {
  const dev = quickMsgDevice.value
  const content = quickMsgContent.value.trim()
  if (!dev || !content) return
  quickMsgSending.value = true
  try {
    await sendMessage({
      device_ids: [dev.id],
      title: '课堂提醒',
      content,
      allow_close: true,
    })
    ElMessage.success(`已发送提醒给 ${deviceFriendlyName(dev)}`)
    quickMsgVisible.value = false
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '发送失败')
  } finally {
    quickMsgSending.value = false
  }
}

// ── 统一右键菜单（ContextMenu.vue） ──
const ctxMenu = reactive<{ visible: boolean; x: number; y: number; device: Device | null }>({
  visible: false,
  x: 0,
  y: 0,
  device: null,
})

function openTileContextMenu(e: MouseEvent, device: Device) {
  ctxMenu.x = e.clientX
  ctxMenu.y = e.clientY
  ctxMenu.device = device
  ctxMenu.visible = true
}

const ctxMenuItems = computed<ContextMenuItem[]>(() => {
  const dev = ctxMenu.device
  if (!dev) return []
  const isPinned = pinnedSet.value.has(dev.id)
  const items: ContextMenuItem[] = [
    { label: '放大监看', action: () => { void openFocusViewer(dev.id) } },
    { label: isPinned ? '取消置顶关注' : '置顶关注', action: () => togglePin(dev.id) },
    { label: '高清截图 (1080p)', action: () => { void requestAndShowHires(dev) }, disabled: !dev.online },
    { label: '刷新该机画面', action: () => { void reconcileStreaming([dev.id]) }, disabled: !dev.online || !monitoringActive.value },
  ]

  const ctlItems: ContextMenuItem[] = []
  if (canLock.value && !dev.headless) {
    ctlItems.push({
      label: dev.lock_screen ? '解锁屏幕' : '锁定屏幕',
      action: () => { void toggleDeviceLock(dev) },
      disabled: !dev.online,
    })
    ctlItems.push({
      label: dev.input_lock ? '解锁键鼠' : '锁定键鼠',
      action: () => { void toggleDeviceInputLock(dev) },
      disabled: !dev.online,
    })
  }
  if (canMessage.value && !dev.headless) {
    ctlItems.push({
      label: '发送课堂提醒',
      action: () => openQuickMessage(dev),
      disabled: !dev.online,
    })
  }
  if (ctlItems.length > 0) {
    items.push({ separator: true }, ...ctlItems)
  }

  const navItems: ContextMenuItem[] = []
  if (canRemoteDesktop.value) {
    navItems.push({
      label: '打开远程桌面',
      action: () => gotoRemoteDesktop(dev.id),
      disabled: !dev.online,
    })
  }
  if (canProcess.value && !dev.headless) {
    navItems.push({
      label: '查看进程列表',
      action: () => gotoProcesses(dev.id),
      disabled: !dev.online,
    })
  }
  if (navItems.length > 0) {
    items.push({ separator: true }, ...navItems)
  }

  return items
})

// ── 指定设备挑选弹窗 ──
const customPickerVisible = ref(false)
const pickerSearch = ref('')
const pickerGroupId = ref<number | 'all'>('all')
const pickerDraftIds = ref<string[]>([])
const pickerDraftSet = computed(() => new Set(pickerDraftIds.value))

const pickerFilteredDevices = computed(() => {
  const q = pickerSearch.value.trim().toLowerCase()
  return devicesStore.sortedDevices.filter(d => {
    if (pickerGroupId.value !== 'all' && d.group_id !== pickerGroupId.value) return false
    if (!q) return true
    const hay = `${d.bound_student_name || ''} ${d.name || ''} ${d.id} ${d.ip || ''} ${d.group_name || ''}`.toLowerCase()
    return hay.includes(q)
  })
})

function openCustomPicker() {
  pickerDraftIds.value = customDeviceIds.value.length > 0
    ? [...customDeviceIds.value]
    : [...devicesStore.selectedIds]
  pickerSearch.value = ''
  pickerGroupId.value = 'all'
  customPickerVisible.value = true
}

function togglePickerDraft(id: string) {
  if (pickerDraftSet.value.has(id)) {
    pickerDraftIds.value = pickerDraftIds.value.filter(x => x !== id)
  } else {
    pickerDraftIds.value = [...pickerDraftIds.value, id]
  }
}

function pickerSelectFilteredOnline() {
  const next = new Set(pickerDraftIds.value)
  for (const d of pickerFilteredDevices.value) {
    if (d.online) next.add(d.id)
  }
  pickerDraftIds.value = [...next]
}

function pickerSelectFilteredAll() {
  const next = new Set(pickerDraftIds.value)
  for (const d of pickerFilteredDevices.value) {
    next.add(d.id)
  }
  pickerDraftIds.value = [...next]
}

function pickerImportDashboardSelected() {
  pickerDraftIds.value = [...devicesStore.selectedIds]
}

function confirmCustomPicker() {
  customDeviceIds.value = [...pickerDraftIds.value]
  scopeMode.value = 'custom'
  currentPage.value = 1
  customPickerVisible.value = false
  scheduleReconcile(60)
}

// ── 键盘快捷键（聚焦巡检 + 全屏退出） ──
function onKeydown(e: KeyboardEvent) {
  const target = e.target as HTMLElement | null
  const inInput = !!target && (
    target.tagName === 'INPUT' ||
    target.tagName === 'TEXTAREA' ||
    target.isContentEditable
  )
  if (inInput) return

  if (store.focusDeviceId !== null && !hiresDialogVisible.value && !quickMsgVisible.value) {
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      void stepFocusDevice(-1)
      return
    }
    if (e.key === 'ArrowRight') {
      e.preventDefault()
      void stepFocusDevice(1)
      return
    }
    if ((e.key === 's' || e.key === 'S') && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault()
      void captureFocusHires()
      return
    }
    return
  }

  if (e.key === 'Escape' && pseudoFullscreen.value) {
    pseudoFullscreen.value = false
    isFullscreen.value = false
  }
}

// ── 实时 WS 联动 & 生命周期 ──
let unsubAll: (() => void) | null = null
const lastConnEpochByDevice = new Map<string, number>()

onMounted(async () => {
  adminWs.connect()
  window.addEventListener('keydown', onKeydown)
  document.addEventListener('fullscreenchange', onFullscreenChange)

  nowTicker = setInterval(() => {
    nowTick.value = Date.now()
  }, 2000)

  patrolCountdown.value = patrolIntervalSec.value
  patrolTicker = setInterval(() => {
    if (
      patrolIntervalSec.value <= 0 ||
      pagination.value.totalPages <= 1 ||
      !monitoringActive.value ||
      paused.value ||
      store.focusDeviceId !== null ||
      wallHovered.value ||
      document.hidden
    ) {
      return
    }
    if (patrolCountdown.value <= 1) {
      patrolCountdown.value = patrolIntervalSec.value
      stepPage(1)
    } else {
      patrolCountdown.value -= 1
    }
  }, 1000)

  // 订阅设备在线/重连/状态/前台应用变化，保证监控墙全实时同步
  const unsubStatus = adminWs.subscribe('device_status', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const nowOnline = msg?.status === 'online'
    let epochChanged = false
    if (typeof msg?.conn_epoch === 'number') {
      const prev = lastConnEpochByDevice.get(id)
      epochChanged = prev !== undefined && msg.conn_epoch !== prev
      lastConnEpochByDevice.set(id, msg.conn_epoch)
    }
    const dev = devicesStore.devices.find(d => d.id === id)
    if (!dev) {
      if (nowOnline) void devicesStore.refreshDevices()
      return
    }
    const wasOnline = !!dev.online
    dev.online = nowOnline
    if (typeof msg?.headless === 'boolean') dev.headless = msg.headless

    if (nowOnline && (!wasOnline || epochChanged)) {
      appliedStreamSig.delete(id)
      scheduleReconcile(120, [id])
    } else if (!nowOnline && wasOnline) {
      appliedStreamSig.delete(id)
      scheduleReconcile(120)
    }
  })

  const unsubState = adminWs.subscribe('device_state_changed', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    if (typeof msg.lock_screen === 'boolean') d.lock_screen = msg.lock_screen
    if (typeof msg.input_lock === 'boolean') d.input_lock = msg.input_lock
    if (typeof msg.desktop_lock === 'boolean') d.desktop_lock = msg.desktop_lock
    if (typeof msg.hotkey_block === 'boolean') d.hotkey_block = msg.hotkey_block
  })

  const unsubFg = adminWs.subscribe('device_foreground_changed', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    d.foreground_app = String(msg.foreground_app || '')
    d.foreground_title = String(msg.foreground_title || '')
    d.foreground_at = String(msg.foreground_at || '')
  })

  unsubAll = () => {
    unsubStatus()
    unsubState()
    unsubFg()
  }

  await Promise.all([
    devicesStore.refreshDevices(),
    groupsStore.refreshGroups(),
    devicesStore.refreshCheckinSession(),
  ])
  if (isUnmounted) return

  isMounted = true
  // 若 URL 携带 ?device=xxx，直接聚焦该机
  const routeDevice = Array.isArray(route.query.device) ? route.query.device[0] : route.query.device
  await nextTick()
  if (isUnmounted) return
  setupFrameObserver()
  if (routeDevice && typeof routeDevice === 'string') {
    await openFocusViewer(routeDevice)
  } else {
    await reconcileStreaming()
  }
})

onBeforeUnmount(() => {
  isUnmounted = true
  isMounted = false
  window.removeEventListener('keydown', onKeydown)
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  if (nowTicker) { clearInterval(nowTicker); nowTicker = null }
  if (patrolTicker) { clearInterval(patrolTicker); patrolTicker = null }
  if (reconcileTimer) { clearTimeout(reconcileTimer); reconcileTimer = null }
  if (frameObserver) { frameObserver.disconnect(); frameObserver = null }
  if (unsubAll) { unsubAll(); unsubAll = null }
  if (ownedNativeFullscreen.value && document.fullscreenElement === document.documentElement && document.exitFullscreen) {
    document.exitFullscreen().catch(() => { /* ignore */ })
  }
  ownedNativeFullscreen.value = false
  reconcileGuard.invalidate()
  monitorsGuard.invalidate()
  appliedStreamSig.clear()
  store.closeFocus()
  void store.stopStreaming()
})
</script>

<style scoped lang="scss">
.sw-wall {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 100%;

  &.is-fullscreen {
    position: fixed;
    inset: 0;
    z-index: 1500;
    padding: 12px 14px;
    background: var(--canvas);
    overflow: auto;
  }
}

// ── 顶部控制条 ──
.sw-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--surface);
  border: 1px solid var(--line);
  box-shadow: var(--e1);
}

.sw-bar-left,
.sw-bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sw-scope-select {
  width: 170px;
}

.sw-search {
  width: 210px;
}

.sw-mobile-layout {
  width: 84px;
}

.sw-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-600);
  white-space: nowrap;

  .sw-status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--ink-400);
  }

  &.live {
    color: var(--good);
    background: var(--good-soft);
    border-color: color-mix(in srgb, var(--good) 28%, transparent);
    .sw-status-dot {
      background: var(--good);
      box-shadow: 0 0 0 3px color-mix(in srgb, var(--good) 25%, transparent);
    }
  }

  &.paused,
  &.reconnecting {
    color: var(--warn);
    background: var(--warn-soft);
    border-color: color-mix(in srgb, var(--warn) 28%, transparent);
    .sw-status-dot {
      background: var(--warn);
    }
  }
}

.sw-pager {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.sw-page-indicator {
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--ink-700);
  min-width: 38px;
  text-align: center;
}

.sw-patrol-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.sw-alert {
  margin-bottom: 0;
}

// ── 设置浮层 ──
.sw-settings-pop {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sw-pop-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sw-pop-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.sw-pop-meta {
  font-size: 11px;
  font-weight: 500;
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
}

.sw-pop-hint {
  font-size: 12px;
  color: var(--ink-500);
  line-height: 1.45;
}

.sw-pop-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
  color: var(--ink-700);
}

.sw-pop-divider {
  height: 1px;
  background: var(--line);
}

// ── 空状态 ──
.sw-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 48px 16px;
  border-radius: var(--radius-md);
  background: var(--surface);
  border: 1px dashed var(--line);
}

.sw-empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

// ── 监控屏幕墙网格 ──
.sw-grid {
  display: grid;
  grid-template-columns: repeat(var(--sw-cols, 4), minmax(0, 1fr));
  gap: 10px;

  &.layout-auto {
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  }
}

.sw-tile {
  position: relative;
  border-radius: var(--radius-md);
  overflow: hidden;
  border: 1px solid var(--line);
  background: #0f141e;
  cursor: pointer;
  transition: border-color 0.16s var(--ease), box-shadow 0.16s var(--ease), transform 0.16s var(--ease);

  &:hover {
    border-color: var(--brand);
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.22);

    .sw-hover-bar {
      opacity: 1;
      transform: translateY(0);
    }

    .sw-pin-btn {
      opacity: 1;
    }
  }

  &.pinned {
    border-color: color-mix(in srgb, var(--warn) 65%, var(--line));
    .sw-pin-btn {
      opacity: 1;
    }
  }

  &.offline {
    opacity: 0.72;
  }
}

.sw-stage {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: #0f141e;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}

.sw-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
  user-select: none;
}

.sw-grid.fit-cover .sw-img {
  object-fit: cover;
}

.sw-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  color: rgba(226, 232, 240, 0.56);
  font-size: 12px;
  padding: 12px;
  text-align: center;
}

.sw-placeholder-icon {
  opacity: 0.55;
}

// ── 监控画面叠加信息（暗底磨砂，在浅色/深色主题下都清晰可读） ──
.sw-overlay-tl,
.sw-overlay-bl,
.sw-overlay-br {
  position: absolute;
  z-index: 2;
  max-width: calc(100% - 64px);
  padding: 2px 7px;
  border-radius: 6px;
  background: rgba(15, 20, 30, 0.72);
  backdrop-filter: blur(6px);
  color: #f1f5f9;
  font-size: 12px;
  line-height: 1.4;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  pointer-events: none;
}

.sw-overlay-tl {
  top: 6px;
  left: 6px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-weight: 600;
}

.sw-title {
  overflow: hidden;
  text-overflow: ellipsis;
}

.sw-chip-mini {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 4px;
  background: rgba(224, 160, 64, 0.28);
  color: #fcd34d;
  flex-shrink: 0;
}

.sw-overlay-tr {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.sw-badges-inline {
  position: static !important;
}

.sw-pin-btn {
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(15, 20, 30, 0.72);
  color: rgba(241, 245, 249, 0.8);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.15s, background 0.15s, color 0.15s;

  &:hover {
    background: rgba(15, 20, 30, 0.92);
    color: #fbbf24;
  }

  &.active {
    color: #fbbf24;
    background: rgba(15, 20, 30, 0.84);
  }
}

.sw-overlay-bl {
  bottom: 6px;
  left: 6px;
  max-width: 56%;
  font-size: 11px;
  color: rgba(226, 232, 240, 0.9);
}

.sw-overlay-br {
  bottom: 6px;
  right: 6px;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: rgba(226, 232, 240, 0.88);

  &.stale {
    color: rgba(226, 232, 240, 0.62);
  }
}

.sw-hover-bar {
  position: absolute;
  left: 50%;
  bottom: 6px;
  transform: translateX(-50%) translateY(6px);
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 5px;
  border-radius: 8px;
  background: rgba(15, 20, 30, 0.86);
  backdrop-filter: blur(8px);
  border: 1px solid rgba(255, 255, 255, 0.12);
  opacity: 0;
  transition: opacity 0.16s var(--ease), transform 0.16s var(--ease);
}

.sw-act-btn {
  width: 26px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: transparent;
  color: #f1f5f9;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;

  &:hover {
    background: rgba(255, 255, 255, 0.12);
  }

  &.active {
    color: #fbbf24;
  }
}

.sw-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;

  &.on {
    background: var(--good);
  }

  &.off {
    background: var(--bad);
  }
}

// ── 聚焦查看器 ──
.sw-focus-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.sw-focus-id {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.sw-focus-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink-900);
}

.sw-focus-tag {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-600);

  &.warn {
    background: var(--warn-soft);
    color: var(--warn);
    border-color: color-mix(in srgb, var(--warn) 30%, transparent);
  }
}

.sw-focus-meta {
  font-size: 12px;
  color: var(--ink-500);
  font-variant-numeric: tabular-nums;
}

.sw-focus-index {
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--ink-600);
}

.sw-focus-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sw-focus-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sw-focus-stage {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  max-height: 68vh;
  background: #0f141e;
  border-radius: var(--radius-md);
  overflow: hidden;
  border: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: center;

  &:hover .sw-nav-arrow {
    opacity: 1;
  }
}

.sw-focus-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.sw-focus-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  color: rgba(226, 232, 240, 0.65);
  font-size: 14px;
}

.sw-nav-arrow {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  width: 38px;
  height: 56px;
  border: 0;
  border-radius: 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(15, 20, 30, 0.68);
  color: #f8fafc;
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.16s, background 0.16s;

  &:hover {
    background: rgba(15, 20, 30, 0.9);
  }

  &.left { left: 10px; }
  &.right { right: 10px; }
}

.sw-focus-fg {
  position: absolute;
  left: 10px;
  bottom: 10px;
  max-width: calc(100% - 20px);
  padding: 4px 10px;
  border-radius: 6px;
  background: rgba(15, 20, 30, 0.78);
  backdrop-filter: blur(6px);
  color: #f1f5f9;
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.sw-monitor-strip {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  border: 1px solid var(--line);
}

.sw-monitor-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-600);
}

.sw-monitor-pills {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.sw-mon-pill {
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-700);
  border-radius: 8px;
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.15s;

  &:hover {
    border-color: var(--brand);
    color: var(--brand);
  }

  &.active {
    background: var(--brand-soft);
    border-color: var(--brand);
    color: var(--brand-ink);
    font-weight: 600;
  }
}

.sw-mon-dim {
  font-size: 11px;
  opacity: 0.75;
  font-variant-numeric: tabular-nums;
}

.sw-focus-dock {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 4px;
}

.sw-dock-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

// ── 高清截图弹窗 ──
.sw-hires-wrap {
  background: #0f141e;
  border-radius: var(--radius-md);
  overflow: hidden;
  border: 1px solid var(--line);
  display: flex;
  justify-content: center;
}

.sw-hires-img {
  max-width: 100%;
  max-height: 70vh;
  object-fit: contain;
  display: block;
}

.sw-hires-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  flex-wrap: wrap;
}

// ── 指定设备挑选弹窗 ──
.sw-picker {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sw-picker-bar {
  display: flex;
  gap: 8px;
}

.sw-picker-quick {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sw-picker-list {
  max-height: 340px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  padding: 4px;
  background: var(--surface-2);
}

.sw-picker-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 6px;
  cursor: pointer;
  transition: background 0.14s;

  &:hover {
    background: var(--surface);
  }

  &.selected {
    background: var(--brand-soft);
  }
}

.sw-picker-name {
  flex: 1;
  font-size: 13px;
  color: var(--ink-900);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sw-picker-group {
  font-size: 11px;
  color: var(--ink-500);
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
}

// ── 响应式 ──
@media (max-width: 1200px) {
  .sw-grid.layout-5x5 {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}

@media (max-width: 900px) {
  .sw-bar {
    padding: 8px 10px;
  }

  .sw-scope-select {
    flex: 1;
    min-width: 136px;
  }

  .sw-search {
    width: 100%;
  }

  .sw-grid,
  .sw-grid.layout-5x5,
  .sw-grid.layout-4x4,
  .sw-grid.layout-3x3 {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }

  .sw-grid.layout-2x2 {
    grid-template-columns: 1fr;
  }

  .sw-hover-bar {
    display: none;
  }

  .sw-pin-btn {
    opacity: 0.9;
  }

  .sw-nav-arrow {
    opacity: 0.85;
  }
}

@media (max-width: 520px) {
  .sw-grid,
  .sw-grid.layout-5x5,
  .sw-grid.layout-4x4,
  .sw-grid.layout-3x3,
  .sw-grid.layout-2x2,
  .sw-grid.layout-auto {
    grid-template-columns: 1fr;
  }
}
</style>
