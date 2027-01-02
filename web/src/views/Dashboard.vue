<template>
  <div
    ref="dashboardRef"
    class="dashboard"
    :class="{ 'box-selecting': boxSelection.active.value }"
    @mousedown="onPageMouseDown"
    @contextmenu="onPageContextMenu"
  >
    <!-- Global box-selection rectangle (viewport-fixed) -->
    <div v-if="boxSelection.active.value" class="selection-rect" :style="boxSelection.selectionStyle.value" />
    <!-- Row 1: Stats -->
<!--    <el-row :gutter="16">
      <el-col :xs="12" :sm="6" :md="6">
        <el-card shadow="never" class="stat-card-wrap">
          <div class="stat-card">
            <div class="stat-icon online">
              <el-icon :size="28"><Monitor /></el-icon>
            </div>
            <div class="stat-info">
              <div class="stat-value">{{ onlineCount }}</div>
              <div class="stat-label">在线设备</div>
            </div>
          </div>
        </el-card>
      </el-col>
      <el-col :xs="12" :sm="6" :md="6">
        <el-card shadow="never" class="stat-card-wrap">
          <div class="stat-card">
            <div class="stat-icon total">
              <el-icon :size="28"><DataBoard /></el-icon>
            </div>
            <div class="stat-info">
              <div class="stat-value">{{ totalCount }}</div>
              <div class="stat-label">总设备数</div>
            </div>
          </div>
        </el-card>
      </el-col>
    </el-row>-->

    <!-- Row 2: Device Grid with live thumbnails -->
    <UiCard>
      <template #header>
        <div class="card-hd">
          <div class="header-left">
            <span>设备概览</span>
            <el-tag v-if="screenwatchStore.streaming" type="success" effect="dark" size="small" class="stream-tag">
              推流中 ({{ screenwatchStore.streamingCount }} 台)
            </el-tag>
            <el-tag v-if="devicesStore.selectedIds.length > 0" type="primary" size="small">
              已选 {{ devicesStore.selectedIds.length }} 台
            </el-tag>
          </div>
          <div class="header-actions">
            <el-select
              v-model="groupFilterId"
              :style="{ width: isMobile ? '110px' : '150px' }"
              placeholder="按班级筛选"
              size="small"
              @visible-change="(v: boolean) => v && groupsStore.refreshGroups()"
            >
              <el-option label="全部班级" value="all" />
              <el-option v-for="g in groups" :key="g.id" :label="g.name" :value="g.id" />
            </el-select>

            <!-- 排序方式 -->
            <el-dropdown size="small" trigger="click" @command="onSortCommand">
              <el-button size="small">
                <el-icon><Sort /></el-icon>
                <span class="ha-label">{{ sortModeLabel }}</span>
                <el-icon class="el-icon--right"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="smart" :class="{ 'is-active': layout.sortMode === 'smart' }">智能（在线优先）</el-dropdown-item>
                  <el-dropdown-item command="name" :class="{ 'is-active': layout.sortMode === 'name' }">名称（自然序）</el-dropdown-item>
                  <el-dropdown-item v-if="hasBatteryDevice" command="battery" :class="{ 'is-active': layout.sortMode === 'battery' }">电量</el-dropdown-item>
                  <el-dropdown-item command="checkin" :class="{ 'is-active': layout.sortMode === 'checkin' }">签到时间（未签到沉底）</el-dropdown-item>
                  <el-dropdown-item command="custom" divided :class="{ 'is-active': layout.sortMode === 'custom' }">自定义顺序</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <el-tooltip v-if="sortDirApplicable" :content="layout.sortDir === 'asc' ? '升序' : '降序'" placement="bottom">
              <el-button size="small" @click="layout.toggleSortDir()">
                <el-icon><component :is="layout.sortDir === 'asc' ? SortUp : SortDown" /></el-icon>
              </el-button>
            </el-tooltip>

            <!-- 排列模式（拖拽手摆，仅桌面端） -->
            <el-tooltip v-if="!isMobile" content="排列模式：拖拽卡片自由摆放（如座位图）" placement="bottom">
              <el-button size="small" :type="arrangeMode ? 'primary' : 'default'" @click="toggleArrange">
                <el-icon><Rank /></el-icon>
                <span class="ha-label">排列</span>
              </el-button>
            </el-tooltip>

            <el-radio-group v-model="viewMode" size="small">
              <el-radio-button value="grid">
                <el-icon><Grid /></el-icon>
              </el-radio-button>
              <el-radio-button value="table">
                <el-icon><List /></el-icon>
              </el-radio-button>
            </el-radio-group>

            <!-- 布局设置 -->
            <el-popover placement="bottom-end" :width="280" trigger="click" :teleported="false">
              <template #reference>
                <el-button size="small" :icon="Setting" circle title="布局设置" />
              </template>
              <div class="layout-pop">
                <div class="lp-row">
                  <span class="lp-label">卡片大小</span>
                  <el-radio-group :model-value="layout.cardSize" size="small" @update:model-value="(v: any) => layout.setCardSize(v)">
                    <el-radio-button value="small">小</el-radio-button>
                    <el-radio-button value="medium">中</el-radio-button>
                    <el-radio-button value="large">大</el-radio-button>
                  </el-radio-group>
                </div>
                <div class="lp-row">
                  <span class="lp-label">每行列数</span>
                  <el-input-number
                    :model-value="layout.columns"
                    :min="0" :max="40" :step="1" size="small" controls-position="right"
                    style="width: 110px"
                    @update:model-value="(v: any) => layout.setColumns(v || 0)"
                  />
                  <span class="lp-hint">0=自动</span>
                </div>
                <div class="lp-row">
                  <span class="lp-label">铺满显示</span>
                  <el-switch :model-value="layout.fillAll" @update:model-value="(v: any) => layout.setFillAll(!!v)" />
                  <span class="lp-hint">显示全部、不内滚</span>
                </div>
                <div class="lp-row" v-if="!layout.fillAll">
                  <span class="lp-label">区域高度</span>
                  <el-slider
                    :model-value="layout.gridHeight || 600"
                    :min="300" :max="1200" :step="20" size="small"
                    style="flex: 1; margin: 0 8px"
                    @update:model-value="(v: any) => layout.setGridHeight(Number(v))"
                  />
                </div>
                <div class="lp-actions">
                  <el-button size="small" @click="resetLayout">恢复默认布局</el-button>
                  <el-button size="small" :disabled="!layout.customOrder.length" @click="layout.clearCustomOrder()">清除自定义顺序</el-button>
                </div>
              </div>
            </el-popover>

            <!-- 锁屏设置 -->
            <el-tooltip content="锁屏设置：自定义锁屏样式与键鼠/声音锁定" placement="bottom">
              <el-button size="small" circle title="锁屏设置" @click="openLockSettingsDialog">
                <span class="lock-gear-wrap">
                  <el-icon><Lock /></el-icon>
                  <el-icon class="gear-badge"><Setting /></el-icon>
                </span>
              </el-button>
            </el-tooltip>
          </div>
        </div>
      </template>

      <!-- WebView2 运行环境提示条（仅当存在在线设备缺失 WebView2 且降级自绘时出现，可收起） -->
      <WebView2EnvNotice
        :devices="filteredDevices"
        allow-select
        @select-missing="selectWebView2MissingDevices"
      />

      <!-- Grid View -->
      <template v-if="viewMode === 'grid'">
        <div v-if="isMobile" class="mobile-select-bar mobile-grid-select-bar">
          <template v-if="mobileSelectMode">
            <el-button text size="small" @click="mobileSelectAll">全选</el-button>
            <el-button text size="small" @click="mobileDeselectAll">取消</el-button>
            <el-button text type="primary" size="small" @click="mobileSelectMode = false">退出多选</el-button>
          </template>
          <template v-else>
            <span class="muted">{{ arrangedDevices.length }} 台设备</span>
            <el-button text type="primary" size="small" @click="mobileSelectMode = true">多选</el-button>
          </template>
        </div>
        <div
          ref="gridRef"
          class="device-grid"
          :class="{ 'arrange-mode': arrangeMode }"
          :style="gridStyle"
        >
          <div
            v-for="(device, index) in arrangedDevices"
            :key="device.id"
            :data-device-id="device.id"
            class="device-card"
            :class="{
              online: device.online,
              offline: !device.online,
              selected: devicesStore.selectedIds.includes(device.id),
              dragging: dragIndex === index,
              'drag-over': arrangeMode && dragOverIndex === index && dragIndex !== index
            }"
            :draggable="arrangeMode"
            @click.exact.stop="!arrangeMode && onGridCardClick(device)"
            @click.ctrl.stop="!arrangeMode && devicesStore.toggleSelect(device.id)"
            @click.meta.stop="!arrangeMode && devicesStore.toggleSelect(device.id)"
            @contextmenu.prevent.stop="!arrangeMode && showContextMenu($event, device)"
            @dragstart="onCardDragStart(index, $event)"
            @dragover.prevent="onCardDragOver(index)"
            @drop.prevent="onCardDrop(index)"
            @dragend="onCardDragEnd"
          >
            <div class="device-screen">
              <img
                v-if="screenwatchStore.frames[device.id]?.image_data_url"
                class="device-thumbnail"
                :src="screenwatchStore.frames[device.id].image_data_url"
                :alt="device.name"
              />
              <el-icon v-else :size="24" :class="device.online ? 'screen-on' : 'screen-off'">
                <Monitor />
              </el-icon>

              <DeviceStatusBadges :device="device" />

              <el-checkbox
                v-if="isMobile && mobileSelectMode"
                class="card-select-check"
                :model-value="devicesStore.selectedIds.includes(device.id)"
                @click.stop
                @change="(val: any) => toggleMobileSelect(device.id, !!val)"
              />
            </div>
            <div class="device-label">
              <span class="device-name" :title="deviceDisplayName(device)">{{ deviceDisplayName(device) }}</span>
            </div>
            <div class="device-meta-row">
              <span class="device-ip">{{ device.ip || '-' }}</span>
              <span
                v-if="device.online && isWebView2Missing(device)"
                class="wv2-fallback-badge"
                :title="webview2Tooltip(device)"
              >
                自绘
              </span>
              <span
                v-if="device.battery_has && device.battery_percent != null && device.battery_percent >= 0"
                class="battery-badge"
                :class="{
                  'battery-low': device.battery_percent < 30 && !device.battery_plugged,
                  'battery-charging': device.battery_plugged,
                }"
                :title="device.battery_plugged ? '充电中' : '使用电池'"
              >
                {{ device.battery_plugged ? '&#x26A1;' : '' }}{{ device.battery_percent }}%
              </span>
            </div>
          </div>
          <el-empty v-if="arrangedDevices.length === 0" class="device-grid-empty" description="暂无设备" />
        </div>
      </template>

      <!-- Table View (desktop) -->
      <template v-else>
        <!-- Mobile: Card List -->
        <div v-if="isMobile" class="device-card-list">
          <div v-if="mobileSelectMode" class="mobile-select-bar">
            <el-button text size="small" @click="mobileSelectAll">全选</el-button>
            <el-button text size="small" @click="mobileDeselectAll">取消</el-button>
            <el-button text type="primary" size="small" @click="mobileSelectMode = false">退出选择</el-button>
          </div>
          <div v-else class="mobile-select-bar">
            <span class="muted">{{ filteredDevices.length }} 台设备</span>
            <el-button text type="primary" size="small" @click="mobileSelectMode = true">选择</el-button>
          </div>

          <MobileListCard
            v-for="device in paginatedDevices"
            :key="device.id"
            :selectable="mobileSelectMode"
            :selected="devicesStore.selectedIds.includes(device.id)"
            :clickable="!mobileSelectMode"
            @update:selected="(val: boolean) => toggleMobileSelect(device.id, val)"
            @click="!mobileSelectMode && openDeviceDetail(device)"
          >
            <template #title>
              <el-icon style="color: var(--accent); margin-right: 4px"><Monitor /></el-icon>
              {{ deviceDisplayName(device) }}
            </template>
            <template #status>
              <el-tag :type="device.online ? 'success' : 'danger'" size="small">
                {{ device.online ? '在线' : '离线' }}
              </el-tag>
            </template>
            <template #meta>
              <span>{{ device.ip || '-' }}</span>
              <el-tag v-if="device.group_name" size="small" type="info">{{ device.group_name }}</el-tag>
              <span v-else>未分组</span>
              <span
                v-if="device.battery_has && device.battery_percent != null && device.battery_percent >= 0"
                class="battery-badge"
                :class="{
                  'battery-low': device.battery_percent < 30 && !device.battery_plugged,
                  'battery-charging': device.battery_plugged,
                }"
              >
                {{ device.battery_plugged ? '&#x26A1;' : '' }}{{ device.battery_percent }}%
              </span>
            </template>
            <template #actions>
              <el-dropdown @command="(cmd: string) => handleRowCommand(cmd, device)">
                <el-button text type="primary" size="small">
                  <el-icon><MoreFilled /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="config">待下发命令</el-dropdown-item>
                    <el-dropdown-item command="delete" divided>删除</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </template>
          </MobileListCard>
          <el-empty v-if="paginatedDevices.length === 0" description="暂无设备" />
        </div>

        <!-- Desktop: Table -->
        <el-table
          v-else
          ref="deviceTableRef"
          :data="paginatedDevices"
          :row-key="(row: any) => row.id"
          style="width: 100%"
          size="small"
          @selection-change="onTableSelectionChange"
        >
          <el-table-column type="selection" width="45" reserve-selection />
          <el-table-column prop="name" label="设备名称" min-width="120">
            <template #default="{ row }">
              <div class="device-name" :title="deviceDisplayName(row)">
                <el-icon><Monitor /></el-icon>
                {{ deviceDisplayName(row) }}
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="ip" label="IP 地址" width="130" />
          <el-table-column prop="group_name" label="班级" width="120">
            <template #default="{ row }">
              <el-tag v-if="row.group_name" size="small" type="info">{{ row.group_name }}</el-tag>
              <span v-else class="muted">未分组</span>
            </template>
          </el-table-column>
          <el-table-column prop="os_info" label="操作系统" min-width="140" show-overflow-tooltip />
          <el-table-column label="UI 环境" width="118">
            <template #default="{ row }">
              <el-tooltip
                v-if="row.webview2_available != null"
                :content="webview2Tooltip(row)"
                placement="top"
                :show-after="200"
              >
                <el-tag :type="webview2TagType(row)" size="small" effect="plain">
                  {{ webview2ShortLabel(row) }}
                </el-tag>
              </el-tooltip>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag :type="row.online ? 'success' : 'danger'" size="small">
                {{ row.online ? '在线' : '离线' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="电量" width="90">
            <template #default="{ row }">
              <span
                v-if="row.battery_has && row.battery_percent != null && row.battery_percent >= 0"
                class="battery-badge"
                :class="{
                  'battery-low': row.battery_percent < 30 && !row.battery_plugged,
                  'battery-charging': row.battery_plugged,
                }"
              >
                {{ row.battery_plugged ? '&#x26A1;' : '' }}{{ row.battery_percent }}%
              </span>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>
          <el-table-column prop="last_seen" label="最后活动" width="170" show-overflow-tooltip />
          <el-table-column label="操作" width="150" fixed="right">
            <template #default="{ row }">
              <el-button text type="primary" size="small" @click="viewConfig(row)">待下发命令</el-button>
              <el-popconfirm title="确定删除此设备？" @confirm="handleDelete(row.id)">
                <template #reference>
                  <el-button text type="danger" size="small">删除</el-button>
                </template>
              </el-popconfirm>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          style="margin-top: 16px"
          :current-page="devicesPage"
          :page-size="devicesPageSize"
          :total="devicesTotal"
          :page-sizes="[20, 50, 100]"
          :layout="isMobile ? 'prev, pager, next' : 'total, sizes, prev, pager, next'"
          :size="isMobile ? 'small' : 'default'"
          @current-change="handleDevicesPageChange"
          @size-change="handleDevicesSizeChange"
        />
      </template>
    </UiCard>

    <!-- Mobile: Bottom action bar for batch operations (grid & table views) -->
    <MobileActionBar
      v-if="isMobile"
      :show="mobileSelectMode && devicesStore.selectedIds.length > 0"
      :count="devicesStore.selectedIds.length"
    >
      <el-button type="warning" size="small" @click="ctxBulkLock">锁屏</el-button>
      <el-button type="success" size="small" @click="ctxBulkUnlock">解锁</el-button>
      <el-button type="danger" size="small" @click="ctxBulkLockInput">锁键鼠</el-button>
      <el-button size="small" @click="ctxBulkUnlockInput">解键鼠</el-button>
    </MobileActionBar>

    <!-- Row 3: Quick Actions (selection-aware) -->
    <UiCard>
      <template #header>
        <div class="card-hd">
          <span>快捷操作</span>
          <div class="quick-actions-meta">
            <el-tag v-if="qaSelectedCount > 0" type="primary" size="small">
              已选 {{ qaSelectedCount }} 台
            </el-tag>
            <el-tag v-else-if="qaEffectiveCount > 0" type="info" size="small">
              未选择 → 默认对所有 {{ qaEffectiveCount }} 台在线设备执行
            </el-tag>
            <el-tag v-else type="info" size="small">暂无在线设备</el-tag>
            <UiButton v-if="qaSelectedCount > 0" variant="text" size="sm" @click="clearSelection">
              清空选择
            </UiButton>
          </div>
        </div>
      </template>

      <!-- 针对已选设备（或未选时默认全部在线）。分组排版，配对动作用按钮组收成开关。 -->
      <!-- 开机可用时不整体变淡（CSS opacity 会叠加到子元素，开机按钮无法单独豁免）；其余按钮自带 disabled 样式 -->
      <div class="qa-panel" :class="{ 'qa-disabled': qaNoEffective && !wolAvailable }">
        <!-- 电源 -->
        <div class="qa-row">
          <div class="qa-row-title">电源</div>
          <div class="qa-row-actions">
            <!-- 开机：仅本地局域网部署显示；不受"无选中/无在线设备"禁用 —— 未选则开机全部 -->
            <el-tooltip
              v-if="wolAvailable"
              placement="top"
              :content="qaSelectedCount > 0 ? `网络唤醒选中的 ${qaSelectedCount} 台设备` : '网络唤醒所有离线设备（需学生机 BIOS/网卡开启网络唤醒）'"
            >
              <el-button type="success" size="small" class="qa-wake-btn" :icon="Sunrise" :loading="qaWaking" @click="qaWake">
                {{ qaSelectedCount > 0 ? `开机 (${qaSelectedCount})` : '开机全部' }}
              </el-button>
            </el-tooltip>
            <el-button type="danger" size="small" :disabled="qaNoEffective" @click="qaShutdown">
              <el-icon><SwitchButton /></el-icon>关机
            </el-button>
            <el-button type="warning" size="small" :disabled="qaNoEffective" @click="qaRestart">
              <el-icon><RefreshRight /></el-icon>重启
            </el-button>
            <el-button size="small" :disabled="qaNoEffective" @click="qaCancelShutdown">
              <el-icon><Close /></el-icon>取消关机/重启
            </el-button>
            <el-button size="small" :disabled="qaNoEffective" @click="qaLogout">
              <el-icon><SwitchButton /></el-icon>注销
            </el-button>
            <el-button size="small" :disabled="qaNoEffective" @click="qaSleep">
              <el-icon><MoonNight /></el-icon>睡眠
            </el-button>
          </div>
        </div>

        <!-- 锁定：键鼠 / 桌面 / 热键 配对收成开关 + 最小化 -->
        <div class="qa-row">
          <div class="qa-row-title">锁定</div>
          <div class="qa-row-actions">
            <div class="qa-toggle">
              <span class="qa-toggle-label">键鼠</span>
              <el-button-group>
                <el-button type="danger" size="small" :disabled="qaNoEffective" @click="qaLockInput">
                  <el-icon><Lock /></el-icon>锁定
                </el-button>
                <el-button size="small" :disabled="qaNoEffective" @click="qaUnlockInput">
                  <el-icon><Unlock /></el-icon>解锁
                </el-button>
              </el-button-group>
            </div>
            <div class="qa-toggle">
              <span class="qa-toggle-label">桌面</span>
              <el-button-group>
                <el-button type="danger" size="small" :disabled="qaNoEffective" @click="qaLockDesktop">
                  <el-icon><Lock /></el-icon>锁定
                </el-button>
                <el-button size="small" :disabled="qaNoEffective" @click="qaUnlockDesktop">
                  <el-icon><Unlock /></el-icon>解锁
                </el-button>
              </el-button-group>
            </div>
            <div class="qa-toggle">
              <span class="qa-toggle-label">系统热键</span>
              <el-button-group>
                <el-button type="danger" size="small" :disabled="qaNoEffective" @click="qaBlockHotkeys">
                  <el-icon><Lock /></el-icon>屏蔽
                </el-button>
                <el-button size="small" :disabled="qaNoEffective" @click="qaUnblockHotkeys">
                  <el-icon><Unlock /></el-icon>恢复
                </el-button>
              </el-button-group>
            </div>
          </div>
        </div>

        <!-- 网页 / 按键 -->
        <div class="qa-row">
          <div class="qa-row-title">网页 / 按键</div>
          <div class="qa-row-actions">
            <el-button type="primary" size="small" :disabled="qaNoEffective" @click="qaOpenUrlDialog = true">
              <el-icon><Link /></el-icon>打开网页
            </el-button>
            <el-button size="small" :disabled="qaNoEffective" @click="qaSendKeysDialog = true">
              <el-icon><EditPen /></el-icon>发送按键
            </el-button>
          </div>
        </div>

        <!-- 音量 -->
        <div class="qa-row qa-row-volume">
          <div class="qa-row-title">音量</div>
          <div class="qa-row-actions qa-volume-actions">
            <el-button-group>
              <el-button size="small" :disabled="qaNoEffective" @click="qaMute">
                <el-icon><Mute /></el-icon>静音
              </el-button>
              <el-button size="small" :disabled="qaNoEffective" @click="qaUnmute">
                <el-icon><Microphone /></el-icon>取消
              </el-button>
            </el-button-group>
            <div class="qa-volume-slider">
              <el-slider v-model="qaVolumeLevel" :min="0" :max="100" :step="5" style="width: 140px" />
              <el-button type="primary" size="small" :disabled="qaNoEffective" @click="qaSetVolume">
                设为 {{ qaVolumeLevel }}%
              </el-button>
            </div>
          </div>
        </div>

        <!-- 约束：音量 / 静音 锁定 + 状态回显 -->
        <div class="qa-row qa-row-lock">
          <div class="qa-row-title">约束</div>
          <div class="qa-row-actions qa-lock-actions">
            <!-- 音量约束 -->
            <div class="qa-lock-group">
              <span class="qa-lock-label">音量</span>
              <el-tag
                :type="volLockSummary.volume.tagType"
                size="small"
                class="qa-lock-tag"
              >{{ volLockSummary.volume.text }}</el-tag>
              <el-button type="warning" size="small" :disabled="qaNoEffective" @click="qaLockVolume">
                <el-icon><Lock /></el-icon>锁 {{ qaVolumeLevel }}%
              </el-button>
              <el-button size="small" :disabled="qaNoEffective || !volLockSummary.volume.anyLocked" @click="qaUnlockVolumeOnly">
                <el-icon><Unlock /></el-icon>解锁
              </el-button>
            </div>

            <!-- 静音约束 -->
            <div class="qa-lock-group">
              <span class="qa-lock-label">静音</span>
              <el-tag
                :type="volLockSummary.mute.tagType"
                size="small"
                class="qa-lock-tag"
              >{{ volLockSummary.mute.text }}</el-tag>
              <el-radio-group
                v-model="qaMuteLockChoice"
                size="small"
                :disabled="qaNoEffective"
                @change="qaApplyMuteLockChoice"
              >
                <el-radio-button value="none">未锁</el-radio-button>
                <el-radio-button value="muted">保持静音</el-radio-button>
                <el-radio-button value="unmuted">禁止静音</el-radio-button>
              </el-radio-group>
            </div>

            <div class="qa-lock-tail">
              <el-button
                size="small"
                :disabled="qaNoEffective || (!volLockSummary.volume.anyLocked && !volLockSummary.mute.anyLocked)"
                @click="qaUnlockAll"
              >
                <el-icon><Unlock /></el-icon>全部解锁
              </el-button>
              <el-button
                text
                type="primary"
                size="small"
                :icon="Refresh"
                :disabled="qaNoEffective"
                :loading="qaLockStatusLoading"
                @click="qaRefreshLockStatus"
              >
                刷新
              </el-button>
            </div>
          </div>
        </div>

        <!-- 设备限制 -->
        <div class="qa-row qa-row-restrict">
          <div class="qa-row-title">限制</div>
          <div class="qa-row-actions qa-lock-actions">
            <div v-for="r in qaRestrictionItems" :key="r.key" class="qa-lock-group qa-restriction-item">
              <span class="qa-lock-label">{{ r.label }}</span>
              <el-tag :type="r.tagType" size="small" class="qa-lock-tag" title="仅统计已知状态；离线设备使用最近一次成功查询的记录">{{ r.text }}</el-tag>
              <el-button-group size="small">
                <el-button type="warning" :disabled="qaNoEffective" @click="qaRestriction(r.key, true)"><el-icon><Lock /></el-icon>锁定</el-button>
                <el-button :disabled="qaNoEffective" @click="qaRestriction(r.key, false)"><el-icon><Unlock /></el-icon>解锁</el-button>
              </el-button-group>
            </div>
            <el-button text type="primary" size="small" :icon="Refresh" :disabled="qaNoEffective" :loading="qaRestrictionStatusLoading" @click="qaRefreshRestrictionStatus">
              刷新
            </el-button>
          </div>
        </div>
      </div>
    </UiCard>

    <!-- Shutdown/Restart dialog (quick actions) -->
    <el-dialog
      v-model="qaPowerDialog.visible"
      :title="qaPowerDialog.action === 'shutdown' ? '关机' : '重启'"
      width="480px"
      :close-on-click-modal="false"
    >
      <el-form label-width="80px">
        <el-form-item label="执行时机">
          <el-radio-group v-model="qaPowerDialog.mode">
            <el-radio value="immediate">立即</el-radio>
            <el-radio value="delay">延迟</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="qaPowerDialog.mode === 'delay'" label="延迟秒数">
          <el-input-number
            v-model="qaPowerDialog.delay"
            :min="1"
            :max="3600"
            :step="10"
            controls-position="right"
          />
          <span style="margin-left: 8px; color: var(--ink-400); font-size: 12px">
            (1–3600 秒)
          </span>
        </el-form-item>
        <el-form-item label="理由">
          <el-input
            v-model="qaPowerDialog.reason"
            type="textarea"
            :rows="2"
            maxlength="500"
            show-word-limit
            placeholder="可选，显示在学生端倒计时对话框中（仅延迟模式有效）"
          />
        </el-form-item>
        <div style="color: var(--ink-400); font-size: 12px; padding-left: 80px; margin-top: -10px">
          {{ qaSelectedCount > 0 ? `已选 ${qaSelectedCount} 台设备` : `未选择 → 将对所有 ${qaEffectiveCount} 台在线设备执行` }}
          · 立即模式下系统不显示倒计时与理由
        </div>
      </el-form>
      <template #footer>
        <el-button @click="qaPowerDialog.visible = false">取消</el-button>
        <el-button
          :type="qaPowerDialog.action === 'shutdown' ? 'danger' : 'warning'"
          :loading="qaPowerDialog.submitting"
          @click="qaPowerSubmit"
        >
          确认{{ qaPowerDialog.action === 'shutdown' ? '关机' : '重启' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- Open URL dialog (quick actions) — 网址库 + 锁定全屏 + 批量 + 收回 -->
    <el-dialog v-model="qaOpenUrlDialog" title="打开网页" width="660px">
      <div class="qa-openurl-target">
        {{ qaSelectedCount > 0 ? `已选 ${qaSelectedCount} 台设备` : `未选择 → 将对所有 ${qaEffectiveCount} 台在线设备下发` }}
      </div>
      <OpenWebpage variant="full" :targets="qaSelectedIds" :target-count="qaEffectiveCount" />
    </el-dialog>

    <!-- Send keys dialog (quick actions) — 常用快捷键 + 自定义组合(含键盘捕获) + 键入文字 -->
    <el-dialog v-model="qaSendKeysDialog" title="发送按键" width="620px">
      <div class="qa-openurl-target">
        {{ qaSelectedCount > 0 ? `已选 ${qaSelectedCount} 台设备` : `未选择 → 将对所有 ${qaEffectiveCount} 台在线设备下发` }}
      </div>
      <SendKeys variant="full" :targets="qaSelectedIds" :target-count="qaEffectiveCount" />
    </el-dialog>

    <!-- Row 4: Class Overview -->
    <UiCard>
      <template #header>
        <div class="card-hd">
          <span>班级概览</span>
        </div>
      </template>

      <div v-if="groupRows.length > 0" class="group-list">
        <div v-for="group in groupRows" :key="group.group_name" class="group-item">
          <div class="group-header">
            <span class="group-name">{{ group.group_name }}</span>
            <span class="group-count">{{ group.online }} / {{ group.total }}</span>
          </div>
          <UiProgressBar
            :value="group.total > 0 ? Math.round(group.online / group.total * 100) : 0"
            :stroke-width="8"
            :tone="group.online === group.total ? 'good' : 'brand'"
            :format="() => `${group.online}在线`"
          />
        </div>
      </div>
      <el-empty v-else description="暂无分组数据" />
    </UiCard>

    <!-- Device Context Menu -->
    <ContextMenu
      v-model="contextMenu.visible"
      :x="contextMenu.x"
      :y="contextMenu.y"
      :items="deviceMenuItems"
      :header="contextMenu.targetIds.length > 1 ? `操作 ${contextMenu.targetIds.length} 台设备` : undefined"
    />

    <!-- 签到记录查找对话框 (在仪表盘直接弹出,不跳页) -->
    <CheckinByDeviceDialog
      v-model="checkinLookupDialog.visible"
      :device-id="checkinLookupDialog.deviceId"
    />

    <!-- 进程右键菜单 + 关键词弹窗已下沉到共享组件 ProcessPanel，此处不再重复 -->

    <!-- Device Detail Drawer -->
    <el-drawer
      v-model="detailDrawer.visible"
      class="detail-device-drawer"
      direction="rtl"
      :size="isMobile ? '100%' : '70%'"
      append-to-body
      :with-header="false"
      :destroy-on-close="true"
      @close="closeDeviceDetail"
    >
      <DeviceCommandPanel
        :device="detailDevice"
        @close="detailDrawer.visible = false"
        @process-full="openFullProcessList"
        @webrtc-fallback="onDetailWebRtcFallback"
        @webrtc-connected="onDetailWebRtcConnected"
      />
    </el-drawer>

    <!-- Assign Checkin Dialog（与课堂座位图共用） -->
    <AssignCheckinDialog
      v-model="assignDialog.visible"
      :device-id="assignDialog.deviceId"
      :device-name="assignDialog.deviceName"
      @done="devicesStore.fetchDevices()"
    />

    <!-- Rename Dialog -->
    <el-dialog v-model="renameDialog.visible" title="修改计算机名" width="400px" :close-on-click-modal="false">
      <el-form label-width="100px">
        <el-form-item label="当前名称">
          <el-input :model-value="renameDialog.oldName" disabled />
        </el-form-item>
        <el-form-item label="新名称">
          <el-input
            v-model="renameDialog.newName"
            placeholder="请输入新计算机名（最长15个字符）"
            maxlength="15"
            show-word-limit
            @keyup.enter="submitRename"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="renameDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="renameDialog.loading" @click="submitRename">确认</el-button>
      </template>
    </el-dialog>

    <!-- Send Message Dialog -->
    <el-dialog v-model="messageDialog.visible" title="发消息" width="560px" :close-on-click-modal="false">
      <el-form label-width="80px">
        <el-form-item label="目标">
          <div class="msg-target">
            <span v-if="messageDialog.toAllOnline">全部在线设备</span>
            <span v-else>已选中 {{ messageDialog.targetIds.length }} 台设备</span>
            <el-checkbox v-model="messageDialog.toAllOnline" style="margin-left: 12px">
              改为发送给全部在线设备
            </el-checkbox>
          </div>
        </el-form-item>
        <el-form-item label="标题">
          <el-input v-model="messageDialog.title" placeholder="可选，留空显示「老师消息」" maxlength="100" />
        </el-form-item>
        <el-form-item label="格式">
          <el-radio-group v-model="messageDialog.contentType">
            <el-radio value="text">普通文本</el-radio>
            <el-radio value="code">代码 / 等宽（原样保留缩进、空格）</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="内容">
          <el-input
            ref="msgInputRef"
            v-model="messageDialog.content"
            type="textarea"
            :rows="messageDialog.contentType === 'code' ? 12 : 6"
            :input-style="messageDialog.contentType === 'code'
              ? { fontFamily: 'Consolas, Menlo, monospace', whiteSpace: 'pre' }
              : {}"
            :placeholder="messageDialog.contentType === 'text'
              ? '请输入要发送给学生的消息内容，可直接 Ctrl+V 粘贴图片'
              : '请输入要发送给学生的消息内容'"
            maxlength="20000"
            show-word-limit
            @paste="onMessagePaste"
          />
        </el-form-item>
        <el-form-item v-if="messageDialog.contentType === 'text'" label="图片">
          <div class="msg-images">
            <div class="msg-images-toolbar">
              <el-button size="small" @click="msgImageFileInput?.click()">上传图片</el-button>
              <span class="msg-images-hint">或在内容框中 Ctrl+V 粘贴，图片嵌入正文【图N】标记处</span>
              <input
                ref="msgImageFileInput"
                type="file"
                accept="image/*"
                multiple
                style="display: none"
                @change="onMessageImagePick"
              />
            </div>
            <div
              v-if="messageDialog.images.length"
              class="msg-size-tag"
              :class="`msg-size-${msgSizeInfo.level}`"
            >
              发送体积 ≈ {{ msgSizeInfo.sizeMB }} MB · 预计约 {{ msgSizeInfo.estSeconds }} 秒
              <span v-if="msgSizeInfo.level === 'danger'" class="msg-size-danger-hint">
                — 体积较大，学生端接收可能较慢，建议精简图片
              </span>
            </div>
            <div v-if="messageDialog.images.length" class="msg-images-list">
              <div v-for="img in messageDialog.images" :key="img.n" class="msg-image-item">
                <img :src="img.preview" alt="" />
                <div class="msg-image-meta">
                  <span>【图{{ img.n }}】</span>
                  <el-button link type="danger" size="small" @click="removeMessageImage(img.n)">删除</el-button>
                </div>
              </div>
            </div>
          </div>
        </el-form-item>
        <el-form-item v-if="msgTargetsWithOpenWindows.length" label="已有消息">
          <el-checkbox v-model="messageDialog.closePrevious">
            发送前先关闭学生端已有的消息（当前 {{ msgTargetsWithOpenWindows.length }} 台仍打开）
          </el-checkbox>
        </el-form-item>
        <el-form-item label="窗口">
          <div class="msg-window-opts">
            <el-checkbox v-model="messageDialog.allowClose">允许学生关闭窗口</el-checkbox>
            <el-checkbox v-model="messageDialog.allowCopy">允许复制内容</el-checkbox>
            <div v-if="!messageDialog.allowClose" class="msg-noclose-hint">
              禁止关闭后，可在设备右键菜单「关闭消息窗口」远程关闭
            </div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="messageDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="messageDialog.loading" @click="submitSendMessage">发送</el-button>
      </template>
    </el-dialog>

    <!-- 设备待下发命令对话框 -->
    <el-dialog
      v-model="configDialogVisible"
      :title="`待下发命令 - ${currentDevice ? deviceDisplayName(currentDevice) : ''}`"
      :width="isMobile ? '94%' : '700px'"
    >
      <div style="margin-bottom: 12px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
        <el-select v-model="pendingStatusFilter" placeholder="全部状态" clearable size="small" style="width: 120px" @change="loadPendingCommands">
          <el-option label="全部" value="" />
          <el-option label="待发" value="pending" />
          <el-option label="已送达" value="delivered" />
          <el-option label="已过期" value="expired" />
        </el-select>
        <el-button size="small" @click="loadPendingCommands" :loading="pendingLoading">刷新</el-button>
        <el-button size="small" type="danger" :disabled="!pendingSelected.length" @click="cancelSelectedCommands">
          取消选中 ({{ pendingSelected.filter(c => c.status === 'pending').length }})
        </el-button>
      </div>
      <el-table
        :data="pendingCommands"
        v-loading="pendingLoading"
        size="small"
        max-height="360"
        @selection-change="onPendingSelectionChange"
      >
        <el-table-column type="selection" width="40" :selectable="(row: PendingCommand) => row.status === 'pending'" />
        <el-table-column prop="module" label="模块" width="110" />
        <el-table-column prop="action" label="操作" width="140" show-overflow-tooltip />
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="pendingStatusTag(row.status)">{{ pendingStatusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="160" show-overflow-tooltip />
        <el-table-column prop="expires_at" label="过期时间" width="160" show-overflow-tooltip />
      </el-table>
      <el-empty v-if="!pendingLoading && !pendingCommands.length" description="暂无命令记录" />
    </el-dialog>

    <!-- Remote Control Dialog (direct inline RemoteDesktop mount, zero iframe cold-boot delay) -->
    <el-dialog
      v-model="remoteControlDialog.visible"
      :title="`远程控制 - ${remoteControlDialog.deviceName}`"
      width="92%"
      top="3vh"
      :destroy-on-close="true"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      append-to-body
      class="remote-control-dialog"
      @close="closeRemoteControlDialog"
    >
      <RemoteDesktop
        v-if="remoteControlDialog.visible && remoteControlDialog.deviceId"
        :key="remoteControlDialog.deviceId"
        :device-id="remoteControlDialog.deviceId"
        :device-name="remoteControlDialog.deviceName"
        :computer-name="remoteControlDialog.computerName"
        :poster-url="screenwatchStore.frames[remoteControlDialog.deviceId]?.image_data_url || ''"
        embed
        autoconnect
      />
    </el-dialog>

    <!-- 锁屏设置（自定义默认锁屏样式 + 键鼠锁定） -->
    <el-dialog v-model="lockSettingsDialog.visible" title="锁屏设置" width="480px" :close-on-click-modal="false">
      <div style="margin-bottom: 12px; color: var(--el-text-color-secondary); font-size: 13px">
        这里设置的是默认锁屏样式，保存后对所有设备的「锁屏」操作生效。
      </div>
      <el-form label-width="80px" v-loading="lockSettingsDialog.loading">
        <el-form-item label="标题">
          <el-input v-model="lockForm.title" placeholder="课堂锁屏中" maxlength="50" clearable />
        </el-form-item>
        <el-form-item label="提示文本">
          <el-input v-model="lockForm.message" type="textarea" :rows="2" placeholder="课堂已锁屏，请等待老师解锁" maxlength="200" show-word-limit clearable />
        </el-form-item>
        <el-form-item label="背景色">
          <el-color-picker v-model="lockForm.bg_color" show-alpha />
          <span style="margin-left: 12px; color: var(--el-text-color-secondary); font-size: 12px">{{ lockForm.bg_color }}</span>
        </el-form-item>
        <el-form-item label="文字颜色">
          <el-color-picker v-model="lockForm.text_color" />
          <span style="margin-left: 12px; color: var(--el-text-color-secondary); font-size: 12px">{{ lockForm.text_color }}</span>
        </el-form-item>
        <el-divider content-position="left">锁定范围</el-divider>
        <el-form-item label="锁定输入">
          <el-switch v-model="lockForm.lock_input" />
          <span style="margin-left: 12px; color: var(--el-text-color-secondary); font-size: 12px">锁屏时禁用学生键盘/鼠标</span>
        </el-form-item>
        <el-form-item v-if="lockForm.lock_input" label="输入范围">
          <el-checkbox v-model="lockForm.lock_keyboard">键盘</el-checkbox>
          <el-checkbox v-model="lockForm.lock_mouse">鼠标</el-checkbox>
        </el-form-item>
        <el-form-item label="声音锁定">
          <el-switch v-model="lockForm.lock_sound" />
          <span style="margin-left: 12px; color: var(--el-text-color-secondary); font-size: 12px">锁屏时强制静音，学生无法取消；解锁后恢复</span>
        </el-form-item>
        <el-divider content-position="left">预览</el-divider>
        <el-form-item>
          <div style="display: flex; align-items: center; padding: 16px 24px; border-radius: 8px; min-height: 60px; width: 100%;"
            :style="{ backgroundColor: lockForm.bg_color || '#111111', color: lockForm.text_color || '#f2f2f2' }">
            <div>
              <div style="font-weight: bold; font-size: 16px;">{{ lockForm.title || '课堂锁屏中' }}</div>
              <div style="font-size: 13px; margin-top: 4px; opacity: 0.85;">{{ lockForm.message || '课堂已锁屏，请等待老师解锁' }}</div>
            </div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="lockSettingsDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="lockSettingsDialog.saving" @click="handleSaveLockSettings">保存为默认</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'Dashboard' })
import { computed, onMounted, reactive, ref, onBeforeUnmount, onActivated, onDeactivated, watch, nextTick } from 'vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import { UiProgressBar } from '@/components/ui'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import CheckinByDeviceDialog from '@/components/common/CheckinByDeviceDialog.vue'
import AssignCheckinDialog from '@/components/common/AssignCheckinDialog.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import MobileActionBar from '@/components/common/MobileActionBar.vue'
import { usePagination } from '@/composables/usePagination'
import { useRestrictionStatus } from '@/composables/useRestrictionStatus'
import { useDevicesStore, type Device } from '@/stores/devices'
import { useGroupsStore } from '@/stores/groups'
import { deviceDisplayName, deviceFriendlyName, deleteDevice, getDevicePendingCommands, cancelPendingCommands, type PendingCommand } from '@/api/devices'
import { useScreenwatchStore } from '@/stores/screenwatch'
import { useLicenseStore } from '@/stores/license'
import { useAuthStore } from '@/stores/auth'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import DeviceCommandPanel from '@/components/device/DeviceCommandPanel.vue'
import RemoteDesktop from '@/views/RemoteDesktop.vue'
import OpenWebpage from '@/components/device/OpenWebpage.vue'
import SendKeys from '@/components/device/SendKeys.vue'
import {
  lockScreens, unlockScreens, lockInput, unlockInput,
  lockDesktop, unlockDesktop, blockHotkeys, unblockHotkeys,
  getLockSettings, saveLockSettings, type LockScreenOptions,
} from '@/api/classroom'
import {
  shutdownDevices, restartDevices, cancelShutdown, renameComputer,
  logoutDevices, sleepDevices,
  sendVolumeCommand, lockVolume,
  unlockVolume, unlockVolumeOnly, unlockMuteOnly,
  getVolumeLockStatus,
  setRestrictions,
  getWolStatus, wakeDevices,
  type VolumeLockState,
} from '@/api/sysctl'
import { sendMessage, closeMessageWindows, type MessageImage } from '@/api/message'
import { compressImageIfNeeded, pickImageFromPaste, isAnimatedImage } from '@/composables/useImageUpload'
import { getActiveSession, unbindStudent, cancelForceCheckin } from '@/api/classSession'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useNotificationsStore } from '@/stores/notifications'
import {
  Monitor, List, Refresh,
  Lock, Unlock, Grid,
  SwitchButton, RefreshRight, Link, EditPen,
  Mute, Microphone, MoonNight, Close, MoreFilled,
  Sort, SortUp, SortDown, Rank, Setting, ArrowDown, Sunrise,
} from '@element-plus/icons-vue'
import { useDeviceLayoutStore, sortDeviceList } from '@/stores/deviceLayout'
import { useRoute, useRouter } from 'vue-router'
import DeviceStatusBadges from '@/components/dashboard/DeviceStatusBadges.vue'
import WebView2EnvNotice from '@/components/common/WebView2EnvNotice.vue'
import {
  isWebView2Missing,
  webview2ShortLabel,
  webview2TagType,
  webview2Tooltip,
} from '@/utils/webview2Status'
import { useDeviceBoxSelection } from '@/composables/useDeviceBoxSelection'
import { createLatestRequest } from '@/utils/latestRequest'

const route = useRoute()
const router = useRouter()
const layout = useDeviceLayoutStore()
const devicesStore = useDevicesStore()
const groupsStore = useGroupsStore()
const screenwatchStore = useScreenwatchStore()
const licenseStore = useLicenseStore()
const authStore = useAuthStore()
const adminWs = useAdminWebSocketStore()
const canRemoteDesktop = computed(
  () => licenseStore.hasFeature('remotedesktop') && authStore.hasFeature('remotedesktop'),
)

const viewMode = ref<'grid' | 'table'>('grid')
const isMobile = ref(window.innerWidth <= 900)

const devices = computed(() => devicesStore.sortedDevices)

// ============ 设备管理：班级筛选 + 分页 + 行操作（从 Devices.vue 合并）============
const groups = computed(() => groupsStore.groups)
const groupFilterId = ref<number | 'all'>('all')

// 班级筛选作用于网格与表格共用的设备列表
const filteredDevices = computed(() => {
  if (groupFilterId.value === 'all') return devices.value
  return devices.value.filter(d => d.group_id === groupFilterId.value)
})

function selectWebView2MissingDevices(ids: string[]) {
  if (!ids.length) return
  devicesStore.selectedIds = ids.slice()
  ElMessage.info(`已选中 ${ids.length} 台未安装 WebView2 的在线设备`)
}

// ===== 设备概览：排序 / 布局 / 拖拽排列（偏好存 localStorage）=====
// 排序逻辑已抽到 stores/deviceLayout.ts::sortDeviceList（与课堂签到座位图同源）。
const hasBatteryDevice = computed(() => devices.value.some(d => d.battery_has))
const sortDirApplicable = computed(() =>
  layout.sortMode === 'name' || layout.sortMode === 'battery' || layout.sortMode === 'checkin')
const sortModeLabel = computed(() => ({
  smart: '智能', name: '名称', battery: '电量', checkin: '签到时间', custom: '自定义',
}[layout.sortMode] || '智能'))

const viewDevices = computed(() => filteredDevices.value)

// 排序后的设备列表（网格 + 表格共用）— 复用共享排序器，与座位图同源
const arrangedDevices = computed(() =>
  sortDeviceList(
    viewDevices.value,
    { sortMode: layout.sortMode, sortDir: layout.sortDir, customOrder: layout.customOrder },
    { checkedInDeviceIdSet: devicesStore.checkedInDeviceIdSet, checkedInBoundAt: devicesStore.checkedInBoundAt },
  )
)

function onSortCommand(mode: string) {
  layout.setSortMode(mode as any)
  if (mode !== 'custom' && arrangeMode.value) arrangeMode.value = false
}

// 网格密度 / 列数 / 高度 → 内联样式（移动端交给 CSS 媒体查询）
const cardMin = computed(() => (layout.cardSize === 'small' ? 120 : layout.cardSize === 'large' ? 220 : 160))
const gridStyle = computed((): Record<string, string> => {
  const s: Record<string, string> = {}
  if (isMobile.value) return s
  s.gridTemplateColumns = layout.columns > 0
    ? `repeat(${layout.columns}, minmax(0, 1fr))`
    : `repeat(auto-fill, minmax(${cardMin.value}px, 1fr))`
  s.maxHeight = layout.fillAll ? 'none' : `${layout.gridHeight > 0 ? layout.gridHeight : 600}px`
  return s
})

function resetLayout() {
  layout.setCardSize('medium')
  layout.setColumns(0)
  layout.setGridHeight(0)
  layout.setFillAll(false)
}

// 拖拽排列模式
const arrangeMode = ref(false)
const dragIndex = ref<number | null>(null)
const dragOverIndex = ref<number | null>(null)

function toggleArrange() {
  arrangeMode.value = !arrangeMode.value
  if (arrangeMode.value) {
    viewMode.value = 'grid'
    // 以当前全部设备（非仅筛选子集）的可见顺序作为自定义顺序起点，避免丢失未筛选到的设备
    if (layout.sortMode !== 'custom' || !layout.customOrder.length) {
      layout.setCustomOrder(devices.value.map(d => d.id))
      layout.setSortMode('custom')
    }
  }
}

function onCardDragStart(index: number, e: DragEvent) {
  if (!arrangeMode.value) return
  dragIndex.value = index
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move'
}
function onCardDragOver(index: number) {
  if (!arrangeMode.value) return
  dragOverIndex.value = index
}
function onCardDrop(index: number) {
  if (!arrangeMode.value || dragIndex.value === null) return
  const visible = arrangedDevices.value.map(d => d.id)
  const from = dragIndex.value
  if (from !== index) {
    const [moved] = visible.splice(from, 1)
    visible.splice(index, 0, moved)
    // 合并：保留当前筛选视图之外、既有自定义顺序中的设备（追加在后，避免被覆盖丢失）
    const visibleSet = new Set(visible)
    const others = layout.customOrder.filter(id => !visibleSet.has(id))
    layout.setCustomOrder([...visible, ...others])
  }
  dragIndex.value = null
  dragOverIndex.value = null
}
function onCardDragEnd() {
  dragIndex.value = null
  dragOverIndex.value = null
}

// 表格分页（网格视图始终展示全部，作为监看面板）
const {
  currentPage: devicesPage,
  pageSize: devicesPageSize,
  total: devicesTotal,
  paginatedData: paginatedDevices,
  handlePageChange: handleDevicesPageChange,
  handleSizeChange: handleDevicesSizeChange,
  resetPage: resetDevicesPage,
} = usePagination(arrangedDevices, 20)

// 班级筛选变化时回到第一页
watch(groupFilterId, () => resetDevicesPage())

// 移动端选择模式
const mobileSelectMode = ref(false)
watch(isMobile, (mobile) => {
  if (mobile && arrangeMode.value) arrangeMode.value = false
})

function onGridCardClick(device: Device) {
  if (isMobile.value && mobileSelectMode.value) {
    devicesStore.toggleSelect(device.id)
    return
  }
  openDeviceDetail(device)
}

const groupRows = computed(() => {
  const byName = new Map<string, { total: number; online: number }>()
  for (const d of devicesStore.devices) {
    const name = String(d.group_name || '未分组').trim() || '未分组'
    const cur = byName.get(name) || { total: 0, online: 0 }
    cur.total += 1
    if (d.online) cur.online += 1
    byName.set(name, cur)
  }
  return Array.from(byName.entries())
    .map(([group_name, v]) => ({ group_name, total: v.total, online: v.online, offline: v.total - v.online }))
    .sort((a, b) => b.total - a.total)
})

// ============ Auto Streaming ============
// 仅对“网格视图中视口内可见”的在线设备推流（B）；提帧到 2fps 让缩略图更跟手（E）。
const DASHBOARD_STREAM_PARAMS = { fps: 2, max_width: 320, max_height: 180, quality: 45 }
const DETAIL_HD_STREAM_PARAMS = { fps: 3, max_width: 1280, max_height: 720, quality: 70 }

// 视口内可见的设备卡片 id 集合，由 IntersectionObserver 维护
const visibleIds = ref<Set<string>>(new Set())
let frameObserver: IntersectionObserver | null = null
let reconcileTimer: ReturnType<typeof setTimeout> | null = null
// keep-alive 激活态守卫：切离仪表盘（如进入屏幕监看页）后屏蔽后台 watch/WS 回调，避免误停或覆写其它页推流
let dashboardActive = true

// 把当前应推流集合与实际推流集合对齐：起新增、停移除。
// 聚焦看大屏时由聚焦逻辑接管，这里直接跳过；表格视图无缩略图则全停。
function reconcileVisibleStreaming() {
  if (!dashboardActive) return
  if (detailDrawer.visible) return // 聚焦模式：由 openDeviceDetail/closeDeviceDetail 管控
  if (viewMode.value !== 'grid') {
    if (screenwatchStore.streamingDeviceIds.length) {
      screenwatchStore.stopSpecific([...screenwatchStore.streamingDeviceIds])
    }
    return
  }
  const desired = devicesStore.devices
    .filter(d => d.online && visibleIds.value.has(d.id))
    .map(d => d.id)
  const desiredSet = new Set(desired)
  const cur = screenwatchStore.streamingDeviceIds
  const toStart = desired.filter(id => !cur.includes(id))
  const toStop = cur.filter(id => !desiredSet.has(id))
  if (toStart.length) screenwatchStore.streamSpecific(toStart, DASHBOARD_STREAM_PARAMS)
  if (toStop.length) screenwatchStore.stopSpecific(toStop)
}

function scheduleReconcile(delay = 300) {
  if (reconcileTimer) clearTimeout(reconcileTimer)
  reconcileTimer = setTimeout(() => { reconcileVisibleStreaming() }, delay)
}

// (重新)观察当前所有设备卡片。设备列表变化导致 DOM 增删时需重挂。
function setupFrameObserver() {
  if (!dashboardActive) return
  if (typeof IntersectionObserver === 'undefined') {
    // 不支持则退化为“全部在线即可见”
    visibleIds.value = new Set(devicesStore.devices.filter(d => d.online).map(d => d.id))
    return
  }
  if (!frameObserver) {
    frameObserver = new IntersectionObserver((entries) => {
      if (!dashboardActive) return
      const next = new Set(visibleIds.value)
      for (const e of entries) {
        const id = (e.target as HTMLElement).dataset.deviceId
        if (!id) continue
        if (e.isIntersecting) next.add(id)
        else next.delete(id)
      }
      visibleIds.value = next
      scheduleReconcile()
    }, { root: null, rootMargin: '120px', threshold: 0 })
  }
  frameObserver.disconnect()
  const root = gridRef.value
  if (!root) return
  root.querySelectorAll<HTMLElement>('.device-card[data-device-id]').forEach(el => frameObserver!.observe(el))
}

async function startDashboardStreaming() {
  if (!dashboardActive) return
  screenwatchStore.streamFps = DASHBOARD_STREAM_PARAMS.fps
  screenwatchStore.streamWidth = DASHBOARD_STREAM_PARAMS.max_width
  screenwatchStore.streamHeight = DASHBOARD_STREAM_PARAMS.max_height
  screenwatchStore.streamQuality = DASHBOARD_STREAM_PARAMS.quality

  // 先恢复上次缓存帧，再挂观察器并按可见性开流
  await screenwatchStore.loadCachedFrames()
  if (!dashboardActive) return
  await nextTick()
  if (!dashboardActive) return
  setupFrameObserver()
  scheduleReconcile(0)
}

// 设备列表/在线状态变化：重挂观察器（DOM 增删）并重对齐推流集合
watch(
  () => devicesStore.devices.map(d => `${d.id}:${d.online}`).join(','),
  () => {
    if (!dashboardActive) return
    nextTick(() => {
      if (!dashboardActive) return
      setupFrameObserver()
      scheduleReconcile()
    })
  }
)

// 网格/表格切换：表格无缩略图，切走即全停；切回网格重挂观察器
watch(viewMode, () => {
  if (!dashboardActive) return
  nextTick(() => {
    if (!dashboardActive) return
    setupFrameObserver()
    scheduleReconcile(0)
  })
})

// ============ Box Selection ============
const gridRef = ref<HTMLElement | null>(null)
const dashboardRef = ref<HTMLElement | null>(null)

// Selectors that should NOT trigger box-selection (let their own click/mousedown handle it).
const INTERACTIVE_SELECTOR = [
  '.device-card',
  '.action-card',
  '.class-card',
  'button',
  'a',
  'input',
  'select',
  'textarea',
  'label',
  '.el-button',
  '.el-radio-button',
  '.el-radio',
  '.el-checkbox',
  '.el-tag',
  '.el-input',
  '.el-select',
  '.el-dialog',
  '.el-drawer',
  '.dcp',
  '.remote-desktop-page',
  '.el-overlay',
  '.el-dropdown',
  '.el-popper',
  '.el-table',
  '.el-slider',
  '.ctx-menu',
].join(',')

const boxSelection = useDeviceBoxSelection({
  container: dashboardRef,
  cardSelector: '.device-card[data-device-id]',
  enabled: () => viewMode.value === 'grid' && !arrangeMode.value,
  selectedIds: () => devicesStore.selectedIds,
  replaceSelectedIds: (ids) => { devicesStore.selectedIds = ids },
  interactiveSelector: INTERACTIVE_SELECTOR,
})
const onPageMouseDown = boxSelection.onMouseDown

function onPageContextMenu(e: MouseEvent) {
  // Suppress default context menu only when right-clicking on empty background
  const target = e.target as HTMLElement | null
  if (!target) return
  if (!target.closest(INTERACTIVE_SELECTOR)) e.preventDefault()
}

// ============ Context menu (batch-aware) ============
const contextMenu = reactive({ visible: false, x: 0, y: 0, targetIds: [] as string[] })

const deviceMenuItems = computed<ContextMenuItem[]>(() => {
  const multi = contextMenu.targetIds.length > 1
  // 单选时按该设备当前签到状态切换「指定签到 / 解绑签到」
  const singleDevice = multi ? undefined : devicesStore.devices.find(d => d.id === contextMenu.targetIds[0])
  const boundName = String(singleDevice?.bound_student_name || singleDevice?.bound_student_id || '').trim()
  const items: ContextMenuItem[] = [
    { label: '锁屏', action: ctxLock },
    { label: '解锁', action: ctxUnlock },
    { label: '锁定键鼠', action: ctxLockInput },
    { label: '解锁键鼠', action: ctxUnlockInput },
    { label: '修改计算机名', action: ctxRename, disabled: multi },
    { separator: true },
    { label: '关机', action: ctxShutdown },
    { label: '重启', action: ctxRestart },
    { separator: true },
    { label: '远程桌面', action: ctxRemoteDesktop, disabled: multi },
    { label: '文件下发', action: ctxFileDispatch },
    { label: '进程列表', action: ctxProcessList, disabled: multi },
    { label: '文件管理', action: ctxFileBrowse, disabled: multi },
    // 指定/解绑签到：仅在有进行中的课堂时出现（未发起签到时不显示「指定签到」）
    ...(devicesStore.checkinSessionActive ? [
      { separator: true } as ContextMenuItem,
      boundName
        ? { label: `解绑签到（${boundName}）`, action: ctxUnbindCheckin, disabled: multi, danger: true } as ContextMenuItem
        : { label: '指定签到', action: ctxAssignCheckin, disabled: multi } as ContextMenuItem,
      ...(devicesStore.checkinForceActive ? [
        { label: multi ? '取消选中电脑强制签到' : '取消该机强制签到', action: ctxCancelForceCheckin } as ContextMenuItem,
      ] : []),
    ] : []),
  ]
  if (licenseStore.hasFeature('classroom.checkin')) {
    items.push({ label: '查找签到记录', action: ctxLookupCheckin, disabled: multi })
  }
  if (licenseStore.hasFeature('message')) {
    items.push({ separator: true })
    items.push({ label: '发消息', action: ctxSendMessage })
    // 目标里有在线且仍开着消息窗口的设备 → 提供远程关闭（禁止关闭的窗口只能这样关）
    const hasOpenMsgWindows = contextMenu.targetIds.some(id => {
      const d = devicesStore.devices.find(x => x.id === id)
      return !!d && d.online && (d.message_open_windows || 0) > 0
    })
    if (hasOpenMsgWindows) {
      items.push({ label: '关闭消息窗口', action: ctxCloseMessageWindows })
    }
  }
  return items
})

function showContextMenu(e: MouseEvent, device: any) {
  contextMenu.x = e.clientX
  contextMenu.y = e.clientY
  // 如果右键的设备已在多选中,菜单作用到全部选中;否则只作用到该设备
  if (devicesStore.selectedIds.includes(device.id) && devicesStore.selectedIds.length > 1) {
    contextMenu.targetIds = [...devicesStore.selectedIds]
  } else {
    contextMenu.targetIds = [device.id]
  }
  contextMenu.visible = true
}

// ============ 锁屏设置（默认锁屏样式 + 键鼠锁定） ============
const lockSettingsDialog = reactive({ visible: false, loading: false, saving: false })
const lockForm = reactive<LockScreenOptions>({
  message: '',
  bg_color: '#111111',
  text_color: '#f2f2f2',
  title: '',
  lock_input: false,
  lock_keyboard: true,
  lock_mouse: true,
  lock_sound: false,
})

async function openLockSettingsDialog() {
  lockSettingsDialog.visible = true
  // 重置为默认值
  lockForm.message = ''
  lockForm.bg_color = '#111111'
  lockForm.text_color = '#f2f2f2'
  lockForm.title = ''
  lockForm.lock_input = false
  lockForm.lock_keyboard = true
  lockForm.lock_mouse = true
  lockForm.lock_sound = false
  lockSettingsDialog.loading = true
  try {
    const res = await getLockSettings()
    if (res.ok && res.settings) {
      const s = res.settings
      if (s.message) lockForm.message = s.message
      if (s.bg_color) lockForm.bg_color = s.bg_color
      if (s.text_color) lockForm.text_color = s.text_color
      if (s.title) lockForm.title = s.title
      if (s.lock_input !== undefined) lockForm.lock_input = s.lock_input
      if (s.lock_keyboard !== undefined) lockForm.lock_keyboard = s.lock_keyboard
      if (s.lock_mouse !== undefined) lockForm.lock_mouse = s.lock_mouse
      if (s.lock_sound !== undefined) lockForm.lock_sound = s.lock_sound
    }
  } catch {
    // 加载失败时保留默认值，不阻断编辑
  } finally {
    lockSettingsDialog.loading = false
  }
}

async function handleSaveLockSettings() {
  lockSettingsDialog.saving = true
  try {
    const opts: LockScreenOptions = {
      message: lockForm.message || '',
      bg_color: lockForm.bg_color || '#111111',
      text_color: lockForm.text_color || '#f2f2f2',
      title: lockForm.title || '',
      lock_input: lockForm.lock_input ?? false,
      lock_keyboard: lockForm.lock_keyboard ?? true,
      lock_mouse: lockForm.lock_mouse ?? true,
      lock_sound: lockForm.lock_sound ?? false,
    }
    const res = await saveLockSettings(opts)
    if (res.ok) {
      ElMessage.success('锁屏默认设置已保存')
      lockSettingsDialog.visible = false
    } else {
      ElMessage.error('保存失败')
    }
  } catch {
    ElMessage.error('保存失败')
  } finally {
    lockSettingsDialog.saving = false
  }
}

async function ctxLock() {
  try {
    await lockScreens(contextMenu.targetIds)
    ElMessage.success('锁屏命令已下发')
  } catch { ElMessage.error('发送失败') }
}

async function ctxUnlock() {
  try {
    await unlockScreens(contextMenu.targetIds)
    ElMessage.success('解锁命令已下发')
  } catch { ElMessage.error('发送失败') }
}

async function ctxLockInput() {
  try {
    await lockInput(contextMenu.targetIds)
    ElMessage.success('键鼠锁定命令已下发')
  } catch { ElMessage.error('发送失败') }
}

async function ctxUnlockInput() {
  try {
    await unlockInput(contextMenu.targetIds)
    ElMessage.success('键鼠解锁命令已下发')
  } catch { ElMessage.error('发送失败') }
}

function ctxRemoteDesktop() {
  if (contextMenu.targetIds.length > 1) return
  const id = contextMenu.targetIds[0]
  const dev = devicesStore.devices.find(d => d.id === id)
  openRemoteControlDialog(id, dev ? deviceFriendlyName(dev) : id, !!dev?.online, dev?.name || '')
}

// ============ Remote Control Dialog ============
const remoteControlDialog = reactive({
  visible: false,
  deviceId: '',
  deviceName: '',
  computerName: '',
})

function openRemoteControlDialog(deviceId: string, deviceName: string, online: boolean, computerName = '') {
  if (!deviceId) return
  if (!online) {
    ElMessage.warning('设备不在线，无法远程控制')
    return
  }
  if (detailDrawer.visible && detailDrawer.deviceId === deviceId) {
    detailDrawer.visible = false
  }
  remoteControlDialog.deviceId = deviceId
  remoteControlDialog.deviceName = deviceName || deviceId
  remoteControlDialog.computerName = computerName
  remoteControlDialog.visible = true
}

function closeRemoteControlDialog() {
  // destroy-on-close unmounts the inline RemoteDesktop component and cleans up its session
  remoteControlDialog.deviceId = ''
  remoteControlDialog.deviceName = ''
  remoteControlDialog.computerName = ''
}

function ctxFileDispatch() {
  // 右键目标（单台或框选多台）带入文件下发页的目标选择器。
  devicesStore.selectedIds = [...contextMenu.targetIds]
  router.push('/files/dispatch')
}

function ctxProcessList() {
  if (contextMenu.targetIds.length > 1) return
  router.push({ path: '/app-policy/processes', query: { device: contextMenu.targetIds[0] } })
}

function ctxFileBrowse() {
  if (contextMenu.targetIds.length > 1) return
  router.push({ path: '/files/browse', query: { device: contextMenu.targetIds[0] } })
}

async function ctxShutdown() {
  const ids = contextMenu.targetIds
  const count = ids.length
  const label = count === 1
    ? (devicesStore.devices.find(d => d.id === ids[0])?.name || ids[0])
    : `${count} 台设备`
  try {
    await ElMessageBox.confirm(`确定要关闭 ${label} 吗？`, '关机确认', { type: 'warning' })
    const res = await shutdownDevices(ids)
    if (res.ok) {
      ElMessage.success('关机命令已下发')
    } else {
      ElMessage.error(res.error || '关机失败')
    }
  } catch {
    // user cancelled
  }
}

async function ctxRestart() {
  const ids = contextMenu.targetIds
  const count = ids.length
  const label = count === 1
    ? (devicesStore.devices.find(d => d.id === ids[0])?.name || ids[0])
    : `${count} 台设备`
  try {
    await ElMessageBox.confirm(`确定要重启 ${label} 吗？`, '重启确认', { type: 'warning' })
    const res = await restartDevices(ids)
    if (res.ok) {
      ElMessage.success('重启命令已下发')
    } else {
      ElMessage.error(res.error || '重启失败')
    }
  } catch {
    // user cancelled
  }
}

// ============ Rename Dialog ============
const renameDialog = reactive({
  visible: false,
  loading: false,
  deviceId: '',
  oldName: '',
  newName: '',
})

function ctxRename() {
  if (contextMenu.targetIds.length > 1) return
  const deviceId = contextMenu.targetIds[0]
  const device = devicesStore.devices.find(d => d.id === deviceId)
  if (!device) return
  renameDialog.deviceId = device.id
  renameDialog.oldName = device.name
  renameDialog.newName = ''
  renameDialog.loading = false
  renameDialog.visible = true
}

// ============ Send Message Dialog ============
// 图片内联走 WS 命令下发（客户端帧上限 5MB），单张/总量都留足余量（与服务端校验一致）
const MSG_MAX_IMAGES = 10
const MSG_MAX_IMAGE_B64 = 1.5 * 1024 * 1024
const MSG_MAX_TOTAL_B64 = 4.0 * 1024 * 1024
// 发送耗时估算与体积分档（一律以 base64 传输载荷为准，与总量上限口径一致）
const MSG_EST_BYTES_PER_SEC = 512 * 1024   // 保守估算吞吐（~512 KB/s，可调）
const MSG_SIZE_WARN_B64 = 1.0 * 1024 * 1024
const MSG_SIZE_DANGER_B64 = 2.5 * 1024 * 1024

const MSG_WINDOW_PREFS_KEY = 'dashboard.msgWindowPrefs'
function loadMsgWindowPrefs(): { allowClose: boolean; allowCopy: boolean } {
  try {
    const raw = localStorage.getItem(MSG_WINDOW_PREFS_KEY)
    if (raw) {
      const p = JSON.parse(raw)
      return {
        allowClose: typeof p.allowClose === 'boolean' ? p.allowClose : true,
        allowCopy: typeof p.allowCopy === 'boolean' ? p.allowCopy : true,
      }
    }
  } catch { /* 读失败(隐私模式/损坏)降级默认 */ }
  return { allowClose: true, allowCopy: true }
}
function saveMsgWindowPrefs() {
  try {
    localStorage.setItem(MSG_WINDOW_PREFS_KEY, JSON.stringify({
      allowClose: messageDialog.allowClose,
      allowCopy: messageDialog.allowCopy,
    }))
  } catch { /* 写失败(隐私模式/配额)不影响功能 */ }
}

const messageDialog = reactive({
  visible: false,
  loading: false,
  targetIds: [] as string[],
  toAllOnline: false,
  title: '',
  content: '',
  contentType: 'text' as 'text' | 'code',
  images: [] as (MessageImage & { preview: string })[],
  nextImageN: 1,
  allowClose: true,
  allowCopy: true,
  closePrevious: true,
})
watch(() => [messageDialog.allowClose, messageDialog.allowCopy], saveMsgWindowPrefs)

const msgSizeInfo = computed(() => {
  const total = messageDialog.images.reduce((s, i) => s + i.b64.length, 0)
  const sizeMB = (total / 1024 / 1024).toFixed(1)
  const estSeconds = Math.max(1, Math.ceil(total / MSG_EST_BYTES_PER_SEC))
  let level: 'normal' | 'warning' | 'danger' = 'normal'
  if (total > MSG_SIZE_DANGER_B64) level = 'danger'
  else if (total > MSG_SIZE_WARN_B64) level = 'warning'
  return { sizeMB, estSeconds, level }
})

// 目标里在线且仍打开着教师消息窗口的设备（全部在线模式排除大屏）
const msgTargetsWithOpenWindows = computed<string[]>(() => {
  const hasOpen = (d: Device | undefined) =>
    !!d && d.online && (d.message_open_windows || 0) > 0
  if (messageDialog.toAllOnline) {
    return devicesStore.devices
      .filter(d => hasOpen(d))
      .map(d => d.id)
  }
  return messageDialog.targetIds.filter(id =>
    hasOpen(devicesStore.devices.find(d => d.id === id))
  )
})
const msgInputRef = ref()
const msgImageFileInput = ref<HTMLInputElement>()

function ctxSendMessage() {
  messageDialog.targetIds = [...contextMenu.targetIds]
  messageDialog.toAllOnline = false
  messageDialog.title = ''
  messageDialog.content = ''
  messageDialog.contentType = 'text'
  messageDialog.images = []
  messageDialog.nextImageN = 1
  const _prefs = loadMsgWindowPrefs()
  messageDialog.allowClose = _prefs.allowClose
  messageDialog.allowCopy = _prefs.allowCopy
  messageDialog.closePrevious = true
  messageDialog.loading = false
  messageDialog.visible = true
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const s = String(reader.result || '')
      resolve(s.slice(s.indexOf(',') + 1))
    }
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })
}

/** canvas 重编码为 JPEG（铺白底，JPEG 无透明）。粘贴截图多为大体积 PNG，须强转收体积。 */
function reencodeJpegB64(file: File, maxDim: number, quality: number): Promise<string | null> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => {
      URL.revokeObjectURL(url)
      try {
        const ratio = Math.min(1, maxDim / Math.max(img.naturalWidth, img.naturalHeight))
        const w = Math.max(1, Math.round(img.naturalWidth * ratio))
        const h = Math.max(1, Math.round(img.naturalHeight * ratio))
        const canvas = document.createElement('canvas')
        canvas.width = w
        canvas.height = h
        const ctx = canvas.getContext('2d')
        if (!ctx) return resolve(null)
        ctx.fillStyle = '#ffffff'
        ctx.fillRect(0, 0, w, h)
        ctx.drawImage(img, 0, 0, w, h)
        const dataUrl = canvas.toDataURL('image/jpeg', quality)
        resolve(dataUrl.slice(dataUrl.indexOf(',') + 1))
      } catch {
        resolve(null)
      }
    }
    img.onerror = () => {
      URL.revokeObjectURL(url)
      resolve(null)
    }
    img.src = url
  })
}

/** 压到 WS 内联可接受的大小：小图原样保真，大图先通用压缩、仍超限再强转 JPEG。 */
async function prepareMessageImage(file: File): Promise<{ b64: string; mime: string } | null> {
  if (!file.type.startsWith('image/')) {
    ElMessage.warning('仅支持图片文件')
    return null
  }
  // 动图不重编码（重编码只剩首帧）：小于单张上限则原样发，否则拒绝
  if (await isAnimatedImage(file)) {
    const b64 = await fileToBase64(file)
    if (b64.length > MSG_MAX_IMAGE_B64) {
      ElMessage.warning('动图过大，无法随消息发送')
      return null
    }
    return { b64, mime: file.type }
  }
  let f = file
  try {
    f = await compressImageIfNeeded(file, { targetBytes: 900 * 1024, maxDim: 1920, silent: true })
  } catch { /* 压缩失败退回原图，走下方兜底 */ }
  let b64 = await fileToBase64(f)
  let mime = f.type || 'image/jpeg'
  if (b64.length > MSG_MAX_IMAGE_B64) {
    // 大 PNG 截图等：强转 JPEG 收体积
    const jpeg = await reencodeJpegB64(f, 1600, 0.85)
    if (jpeg) {
      b64 = jpeg
      mime = 'image/jpeg'
    }
  }
  if (b64.length > MSG_MAX_IMAGE_B64) {
    ElMessage.warning('图片过大，压缩后仍超出限制')
    return null
  }
  return { b64, mime }
}

/** 在光标处插入文本（图片标记），并把光标移到插入内容之后。 */
function insertAtMessageCursor(token: string) {
  const ta = (msgInputRef.value as any)?.textarea as HTMLTextAreaElement | undefined
  const cur = messageDialog.content
  const start = ta && typeof ta.selectionStart === 'number' ? ta.selectionStart : cur.length
  const end = ta && typeof ta.selectionEnd === 'number' ? ta.selectionEnd : start
  messageDialog.content = cur.slice(0, start) + token + cur.slice(end)
  nextTick(() => {
    if (!ta) return
    const p = start + token.length
    try {
      ta.focus()
      ta.setSelectionRange(p, p)
    } catch { /* 光标复位失败不影响功能 */ }
  })
}

async function addMessageImage(file: File) {
  if (messageDialog.contentType !== 'text') {
    ElMessage.warning('代码模式不支持图片，请切换为普通文本')
    return
  }
  if (messageDialog.images.length >= MSG_MAX_IMAGES) {
    ElMessage.warning(`图片最多 ${MSG_MAX_IMAGES} 张`)
    return
  }
  const prepared = await prepareMessageImage(file)
  if (!prepared) return
  const total = messageDialog.images.reduce((s, i) => s + i.b64.length, 0) + prepared.b64.length
  if (total > MSG_MAX_TOTAL_B64) {
    ElMessage.warning('图片总大小超出限制，请删减图片')
    return
  }
  const n = messageDialog.nextImageN++
  messageDialog.images.push({
    n,
    b64: prepared.b64,
    mime: prepared.mime,
    preview: `data:${prepared.mime};base64,${prepared.b64}`,
  })
  insertAtMessageCursor(`【图${n}】`)
}

async function onMessagePaste(e: ClipboardEvent) {
  if (messageDialog.contentType !== 'text') return
  const file = pickImageFromPaste(e)
  if (!file) return
  e.preventDefault()
  await addMessageImage(file)
}

async function onMessageImagePick(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  for (const f of files) {
    await addMessageImage(f)
  }
}

function removeMessageImage(n: number) {
  messageDialog.images = messageDialog.images.filter(i => i.n !== n)
  messageDialog.content = messageDialog.content.split(`【图${n}】`).join('')
}

async function submitSendMessage() {
  const content = messageDialog.content
  if (!content.trim()) {
    ElMessage.warning('请输入消息内容')
    return
  }
  if (!messageDialog.toAllOnline && messageDialog.targetIds.length === 0) {
    ElMessage.warning('没有目标设备')
    return
  }
  // 只发送正文中仍保留【图N】标记的图片（手动删掉标记的图不发）
  const images = messageDialog.contentType === 'text'
    ? messageDialog.images
        .filter(i => content.includes(`【图${i.n}】`))
        .map(({ n, b64, mime }) => ({ n, b64, mime }))
    : []
  messageDialog.loading = true
  try {
    // 勾选「关闭已有消息」→ 先关旧窗口再发新消息（同连接 WS 有序，旧关先于新弹）
    if (msgTargetsWithOpenWindows.value.length && messageDialog.closePrevious) {
      try {
        await closeMessageWindows(msgTargetsWithOpenWindows.value)
      } catch { /* 关闭旧消息尽力而为，失败不阻断本条发送 */ }
    }
    const res = await sendMessage({
      device_ids: messageDialog.toAllOnline ? [] : messageDialog.targetIds,
      to_all_online: messageDialog.toAllOnline,
      title: messageDialog.title.trim(),
      content,
      content_type: messageDialog.contentType,
      images,
      allow_close: messageDialog.allowClose,
      allow_copy: messageDialog.allowCopy,
    })
    if (res.ok) {
      ElMessage.success(`消息已发送至 ${res.target_count ?? 0} 台设备`)
      messageDialog.visible = false
    } else {
      ElMessage.error(res.error || '发送失败')
    }
  } catch {
    ElMessage.error('请求失败')
  } finally {
    messageDialog.loading = false
  }
}

/** 远程关闭目标设备上仍打开的消息窗口（禁止关闭的窗口只能由此关闭）。 */
async function ctxCloseMessageWindows() {
  const ids = contextMenu.targetIds.filter(id => {
    const d = devicesStore.devices.find(x => x.id === id)
    return !!d && d.online && (d.message_open_windows || 0) > 0
  })
  if (!ids.length) {
    ElMessage.info('目标设备没有打开中的消息窗口')
    return
  }
  try {
    const res = await closeMessageWindows(ids)
    if (res.ok) {
      ElMessage.success(`关闭命令已下发至 ${res.target_count ?? ids.length} 台设备`)
    } else {
      ElMessage.error(res.error || '发送失败')
    }
  } catch {
    ElMessage.error('请求失败')
  }
}

async function submitRename() {
  const name = renameDialog.newName.trim()
  if (!name) {
    ElMessage.warning('请输入新计算机名')
    return
  }
  renameDialog.loading = true
  try {
    const res = await renameComputer(renameDialog.deviceId, name)
    const result = res.results?.[renameDialog.deviceId]
    if (result?.ok) {
      ElMessage.success('计算机名修改成功')
      renameDialog.visible = false
      try {
        await ElMessageBox.confirm(
          '计算机名修改成功，需要重启才能生效。是否立即重启该设备？',
          '是否重启',
          { confirmButtonText: '立即重启', cancelButtonText: '稍后重启', type: 'info' }
        )
        await restartDevices([renameDialog.deviceId])
        ElMessage.success('重启命令已下发')
      } catch {
        // user chose not to restart
      }
    } else {
      ElMessage.error(result?.error || res.error || '修改失败')
    }
  } catch {
    ElMessage.error('请求失败')
  } finally {
    renameDialog.loading = false
  }
}

// ============ Assign Checkin Dialog（共享组件，见 AssignCheckinDialog.vue） ============
const assignDialog = reactive({
  visible: false,
  deviceId: '',
  deviceName: '',
})

function ctxAssignCheckin() {
  if (contextMenu.targetIds.length > 1) return
  const deviceId = contextMenu.targetIds[0]
  const device = devicesStore.devices.find(d => d.id === deviceId)
  if (!device) return
  assignDialog.deviceId = device.id
  assignDialog.deviceName = deviceDisplayName(device)
  assignDialog.visible = true
}

// 已签到设备的右键项：解绑该生在当前课堂的签到
async function ctxUnbindCheckin() {
  if (contextMenu.targetIds.length > 1) return
  const device = devicesStore.devices.find(d => d.id === contextMenu.targetIds[0])
  const studentId = String(device?.bound_student_id || '').trim()
  if (!device || !studentId) return
  const studentName = String(device.bound_student_name || '').trim() || studentId
  try {
    await ElMessageBox.confirm(
      `解绑「${studentName}」在该设备的签到？解绑后学生端可重新签到。`,
      '解绑签到',
      { confirmButtonText: '解绑', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    const session = await getActiveSession()
    if (!session.active || !session.session) {
      ElMessage.warning('当前没有进行中的课堂')
      return
    }
    await unbindStudent(session.session.id, studentId)
    ElMessage.success(`已解绑 ${studentName}`)
    await devicesStore.fetchDevices()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '解绑失败')
  }
}

async function ctxCancelForceCheckin() {
  const ids = [...contextMenu.targetIds]
  if (!ids.length) return
  try {
    const sid = devicesStore.checkinSessionId
    let targetSid = sid
    if (!targetSid) {
      const s = await getActiveSession()
      targetSid = s?.active && s?.session?.id ? Number(s.session.id) : null
    }
    if (!targetSid) {
      ElMessage.warning('当前没有进行中的课堂')
      return
    }
    await cancelForceCheckin(targetSid, { device_ids: ids })
    ElMessage.success(ids.length > 1 ? `已取消 ${ids.length} 台设备的强制签到` : '已取消该设备的强制签到')
    await devicesStore.refreshCheckinSession()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '取消强制签到失败')
  }
}

const checkinLookupDialog = reactive({ visible: false, deviceId: '' })

function ctxLookupCheckin() {
  if (contextMenu.targetIds.length > 1) return
  const deviceId = contextMenu.targetIds[0]
  if (!deviceId) return
  checkinLookupDialog.deviceId = deviceId
  checkinLookupDialog.visible = true
}

// ============ Device Detail Drawer ============
const detailDrawer = reactive({
  visible: false,
  deviceId: '',
  deviceName: '',
  device: null as any,
})
// 抽屉绑定「实时」设备对象：从 store 按 id 查当前对象（store 经 device_status /
// device_state_changed / device_foreground_changed 就地更新，或 fetchDevices 整体替换）。
// 这样 headless↔用户态切换、在线/离线、锁屏态等都会自动反映到打开着的指挥台，
// 而不是停留在点开那一刻的快照。设备被删出列表时回退到最后的快照避免抽屉空白。
const detailDevice = computed<any>(
  () => devicesStore.devices.find(d => d.id === detailDrawer.deviceId) || detailDrawer.device,
)
const detailHdStreaming = ref(false)
const detailUsingWebRtc = ref(false)

const detailStreamGuard = createLatestRequest()

async function openDeviceDetail(device: any) {
  const token = detailStreamGuard.next()
  detailDrawer.deviceId = device.id
  // 抽屉大标题只显示学生姓名(签到时)或计算机名，不带设备 id
  detailDrawer.deviceName =
    (device.bound_student_name && String(device.bound_student_name).trim()) ||
    device.name ||
    device.id
  detailDrawer.device = device
  detailDrawer.visible = true
  detailHdStreaming.value = false
  detailUsingWebRtc.value = !!(device.online && canRemoteDesktop.value)

  // 先仅停掉其它设备的缩略图推流，保留当前设备已有画面供秒开过渡与降级展示；
  // 只有当 WebRTC 实际连接成功（@webrtc-connected）后再停掉本设备 JPEG 推流，避免切流竞态黑屏。
  if (device.online) {
    try {
      const stopIds = screenwatchStore.streamingDeviceIds.filter(id => id !== device.id)
      if (stopIds.length) await screenwatchStore.stopSpecific(stopIds)
      if (!detailStreamGuard.isCurrent(token) || !detailDrawer.visible) return
      if (!detailUsingWebRtc.value) {
        await screenwatchStore.streamSpecific([device.id], DETAIL_HD_STREAM_PARAMS)
        if (!detailStreamGuard.isCurrent(token) || !detailDrawer.visible) return
        detailHdStreaming.value = true
      }
    } catch {
      // fall back to existing low-quality stream
    }
    // 进程列表由抽屉内的 ProcessPanel 组件自动加载（watch deviceId），此处无需触发
  }
}

async function onDetailWebRtcConnected() {
  const token = detailStreamGuard.next()
  const deviceId = detailDrawer.deviceId
  if (!detailDrawer.visible || !deviceId) return
  detailUsingWebRtc.value = true
  detailHdStreaming.value = false
  if (screenwatchStore.streamingDeviceIds.includes(deviceId)) {
    await screenwatchStore.stopSpecific([deviceId])
    if (!detailStreamGuard.isCurrent(token) || !detailDrawer.visible) return
  }
}

async function onDetailWebRtcFallback(fallback: boolean) {
  const token = detailStreamGuard.next()
  const deviceId = detailDrawer.deviceId
  if (!detailDrawer.visible || !deviceId) return
  if (fallback) {
    detailUsingWebRtc.value = false
    if (detailDevice.value?.online) {
      try {
        await screenwatchStore.streamSpecific([deviceId], DETAIL_HD_STREAM_PARAMS)
        if (!detailStreamGuard.isCurrent(token) || !detailDrawer.visible) return
        detailHdStreaming.value = true
      } catch {
        // ignore
      }
    }
  } else {
    // 用户触发重连时保持旧高清看屏不断，等 onDetailWebRtcConnected 真正连上再关闭 JPEG 推流
    detailUsingWebRtc.value = true
  }
}

async function closeDeviceDetail() {
  detailStreamGuard.invalidate()
  const deviceId = detailDrawer.deviceId
  const wasOnline = !!detailDevice.value?.online
  detailHdStreaming.value = false
  detailUsingWebRtc.value = false
  detailDrawer.visible = false

  // 退出聚焦：把聚焦设备降回缩略图参数，再按可见性恢复其余设备推流
  if (deviceId && wasOnline) {
    await screenwatchStore.streamSpecific([deviceId], DASHBOARD_STREAM_PARAMS)
  }
  scheduleReconcile(0)
}

function openFullProcessList() {
  if (!detailDrawer.deviceId) return
  router.push({
    path: '/app-policy/processes',
    query: { device: detailDrawer.deviceId }
  })
  detailDrawer.visible = false
}

// ============ Lifecycle ============
let resizeHandler: (() => void) | null = null
let unsubDeviceState: (() => void) | null = null

// 来自资源告警 toast 的跳转：/dashboard?select=<deviceId> → 选中该设备。
// Dashboard 是 keep-alive 缓存的默认落地页，几乎总是已挂载——onMounted 不会重新触发，
// 因此还需配合下面的 watch 在导航到已缓存视图时也能重新选中。
function applySelectFromQuery() {
  const selectQ = route.query.select
  if (selectQ) {
    devicesStore.selectedIds = [Array.isArray(selectQ) ? String(selectQ[0]) : String(selectQ)]
  }
}

onMounted(async () => {
  await Promise.all([devicesStore.fetchDevices(), groupsStore.fetchGroups()])
  void devicesStore.loadBigscreenPref()
  void refreshWolStatus()

  applySelectFromQuery()

  resizeHandler = () => { isMobile.value = window.innerWidth <= 900 }
  window.addEventListener('resize', resizeHandler)

  // 实时接收锁屏 / 键鼠锁定状态变化，立即刷新设备缩略图徽标
  unsubDeviceState = adminWs.subscribe('device_state_changed', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    if (typeof msg.lock_screen === 'boolean') d.lock_screen = msg.lock_screen
    if (typeof msg.input_lock === 'boolean') d.input_lock = msg.input_lock
    if (typeof msg.desktop_lock === 'boolean') d.desktop_lock = msg.desktop_lock
    if (typeof msg.hotkey_block === 'boolean') d.hotkey_block = msg.hotkey_block
  })

  // 实时接收前台窗口变化，刷新设备指挥台状态条（学生当前开着什么程序）
  const unsubForeground = adminWs.subscribe('device_foreground_changed', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    d.foreground_app = String(msg.foreground_app || '')
    d.foreground_title = String(msg.foreground_title || '')
    d.foreground_at = String(msg.foreground_at || '')
  })
  // 实时接收在线/离线 + headless(登录屏)态变化，立即反映到设备卡片与打开着的指挥台。
  // - C++ Session 0 服务切换登录屏/桌面时不断连 WS，仅发 online + 新 headless + 同 conn_epoch；
  // - 旧版 Python 客户端或设备重启重连时会递增 conn_epoch（或先 offline 再 online），此时立即为
  //   当前打开的详情抽屉 / 网格缩略图补发 start_stream，避免重连后画面永久卡死直到关抽屉。
  const lastConnEpochByDevice = new Map<string, number>()
  const unsubStatus = adminWs.subscribe('device_status', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    const wasOnline = !!d.online
    const nowOnline = msg.status === 'online'
    d.online = nowOnline
    if (typeof msg.headless === 'boolean') d.headless = msg.headless

    let epochChanged = false
    if (typeof msg.conn_epoch === 'number') {
      const prevEpoch = lastConnEpochByDevice.get(id)
      epochChanged = prevEpoch !== undefined && msg.conn_epoch !== prevEpoch
      lastConnEpochByDevice.set(id, msg.conn_epoch)
    }

    const reconnected = nowOnline && (!wasOnline || epochChanged)
    if (dashboardActive && reconnected) {
      if (detailDrawer.visible && detailDrawer.deviceId === id && !detailUsingWebRtc.value) {
        void screenwatchStore.streamSpecific([id], DETAIL_HD_STREAM_PARAMS)
      } else if (!detailDrawer.visible && viewMode.value === 'grid' && screenwatchStore.streamingDeviceIds.includes(id)) {
        void screenwatchStore.streamSpecific([id], DASHBOARD_STREAM_PARAMS)
      }
    }
  })
  // 实时接收学生端消息窗口开/关变化（右键菜单"关闭消息窗口"入口据此显隐）
  const unsubMsgWindows = adminWs.subscribe('device_message_windows_changed', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    d.message_open_windows = Number(msg.open_count || 0)
  })
  // 实时接收学生端 WebView2 环境变化（补装后 60 秒内自动刷新为已安装）
  const unsubNativeUi = adminWs.subscribe('device_native_ui_changed', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id) return
    const d = devicesStore.devices.find(x => x.id === id)
    if (!d) return
    if (typeof msg.webview2_available === 'boolean') d.webview2_available = msg.webview2_available
    if (typeof msg.webview2_version === 'string') d.webview2_version = msg.webview2_version
    if (typeof msg.ui_mode === 'string') d.ui_mode = msg.ui_mode
    if (typeof msg.ui_fallback_reason === 'string') d.ui_fallback_reason = msg.ui_fallback_reason
  })
  const prevUnsubDeviceState = unsubDeviceState
  unsubDeviceState = () => { prevUnsubDeviceState?.(); unsubForeground(); unsubStatus(); unsubMsgWindows(); unsubNativeUi() }

  // Auto-start streaming
  await startDashboardStreaming()
})

onBeforeUnmount(() => {
  dashboardActive = false
  boxSelection.cleanup()
  if (resizeHandler) window.removeEventListener('resize', resizeHandler)
  if (reconcileTimer) { clearTimeout(reconcileTimer); reconcileTimer = null }
  if (frameObserver) { frameObserver.disconnect(); frameObserver = null }
  if (unsubDeviceState) { unsubDeviceState(); unsubDeviceState = null }

  // Auto-stop streaming when leaving dashboard
  screenwatchStore.stopStreaming()
})

// keep-alive 生命周期：切到其他标签时暂停推流，切回时恢复
onActivated(async () => {
  dashboardActive = true
  await startDashboardStreaming()
})

onDeactivated(() => {
  dashboardActive = false
  if (reconcileTimer) { clearTimeout(reconcileTimer); reconcileTimer = null }
  if (frameObserver) { frameObserver.disconnect(); frameObserver = null }
  screenwatchStore.stopStreaming()
  boxSelection.cleanup()
})

// 视图被 keep-alive 缓存时再次导航到 /dashboard?select=... 不会重新触发 onMounted，
// 靠这个 watch 兜底重新选中设备（覆盖资源告警 toast 跳转到已缓存 Dashboard 的常见场景）。
watch(() => route.query.select, () => applySelectFromQuery())

// ============ 设备管理：表格选择 / 行操作 / 详情对话框（从 Devices.vue 合并）============
const deviceTableRef = ref<any>(null)
let syncingTableSelection = false

// 表格勾选 → 写回全局选择（驱动「快捷操作」卡片）
function onTableSelectionChange(rows: Device[]) {
  if (syncingTableSelection) return
  devicesStore.selectedIds = rows.map(d => d.id)
}

// 全局选择变化 → 反向同步到表格勾选（含跨页 reserve-selection）
watch(
  () => devicesStore.selectedIds.slice(),
  (ids) => {
    if (viewMode.value !== 'table' || isMobile.value) return
    const tbl = deviceTableRef.value
    if (!tbl) return
    const idSet = new Set(ids)
    syncingTableSelection = true
    nextTick(() => {
      for (const row of paginatedDevices.value) {
        tbl.toggleRowSelection?.(row, idSet.has(row.id))
      }
      syncingTableSelection = false
    })
  }
)

// 切到表格视图时初始化勾选状态
watch([viewMode, paginatedDevices], () => {
  if (viewMode.value !== 'table' || isMobile.value) return
  const tbl = deviceTableRef.value
  if (!tbl) return
  const idSet = new Set(devicesStore.selectedIds)
  syncingTableSelection = true
  nextTick(() => {
    for (const row of paginatedDevices.value) {
      tbl.toggleRowSelection?.(row, idSet.has(row.id))
    }
    syncingTableSelection = false
  })
})

// --- 移动端选择 ---
function toggleMobileSelect(deviceId: string, val: boolean) {
  if (val) {
    if (!devicesStore.selectedIds.includes(deviceId)) devicesStore.selectedIds.push(deviceId)
  } else {
    devicesStore.selectedIds = devicesStore.selectedIds.filter(id => id !== deviceId)
  }
}
function mobileSelectAll() {
  // 全选是范围展开:偏好感知剔除大屏(单张卡片勾选仍可显式选中大屏)
  const list = viewMode.value === 'grid' ? arrangedDevices.value : paginatedDevices.value
  devicesStore.selectedIds = devicesStore.commandTargetIds(list)
}
function mobileDeselectAll() {
  devicesStore.selectedIds = []
}

// --- 行下拉命令（移动端卡片）---
async function handleRowCommand(command: string, row: Device) {
  const cmd = String(command || '').trim()
  if (cmd === 'config') { await viewConfig(row); return }
  if (cmd === 'delete') {
    try {
      await ElMessageBox.confirm('确定删除此设备？', '确认删除', { type: 'warning' })
    } catch { return }
    await handleDelete(row.id)
  }
}

// --- 移动端底栏批量操作（作用于全局选择）---
async function ctxBulkLock() {
  if (!devicesStore.selectedIds.length) return
  try { await lockScreens(devicesStore.selectedIds); ElMessage.success('锁屏命令已下发') } catch { ElMessage.error('发送失败') }
}
async function ctxBulkUnlock() {
  if (!devicesStore.selectedIds.length) return
  try { await unlockScreens(devicesStore.selectedIds); ElMessage.success('解锁命令已下发') } catch { ElMessage.error('发送失败') }
}
async function ctxBulkLockInput() {
  if (!devicesStore.selectedIds.length) return
  try { await lockInput(devicesStore.selectedIds); ElMessage.success('键鼠锁定命令已下发') } catch { ElMessage.error('发送失败') }
}
async function ctxBulkUnlockInput() {
  if (!devicesStore.selectedIds.length) return
  try { await unlockInput(devicesStore.selectedIds); ElMessage.success('键鼠解锁命令已下发') } catch { ElMessage.error('发送失败') }
}
// --- 删除 ---
async function handleDelete(id: string) {
  try {
    await deleteDevice(id)
    ElMessage.success('删除成功')
    await devicesStore.fetchDevices()
  } catch {
    ElMessage.error('删除失败')
  }
}

// --- 设备待下发命令对话框 ---
const configDialogVisible = ref(false)
const currentDevice = ref<Device | null>(null)
const pendingCommands = ref<PendingCommand[]>([])
const pendingLoading = ref(false)
const pendingStatusFilter = ref('')
const pendingSelected = ref<PendingCommand[]>([])

const pendingCommandsGuard = createLatestRequest()

watch(configDialogVisible, (visible) => {
  if (!visible) {
    pendingCommandsGuard.invalidate()
    pendingLoading.value = false
  }
})

async function viewConfig(device: Device) {
  currentDevice.value = device
  pendingCommands.value = []
  configDialogVisible.value = true
  loadPendingCommands()
}

async function loadPendingCommands() {
  if (!currentDevice.value) {
    pendingCommandsGuard.invalidate()
    pendingCommands.value = []
    pendingLoading.value = false
    return
  }
  const token = pendingCommandsGuard.next()
  pendingLoading.value = true
  try {
    const res = await getDevicePendingCommands(currentDevice.value.id, pendingStatusFilter.value)
    if (!pendingCommandsGuard.isCurrent(token)) return
    pendingCommands.value = res.ok ? res.commands : []
  } catch {
    if (!pendingCommandsGuard.isCurrent(token)) return
    pendingCommands.value = []
  } finally {
    if (pendingCommandsGuard.isCurrent(token)) pendingLoading.value = false
  }
}

async function cancelSelectedCommands() {
  if (!currentDevice.value || !pendingSelected.value.length) return
  const ids = pendingSelected.value.filter(c => c.status === 'pending').map(c => c.id)
  if (!ids.length) {
    ElMessage.warning('没有可取消的待发命令')
    return
  }
  try {
    await ElMessageBox.confirm(`确定取消 ${ids.length} 条待发命令？`, '确认取消', { type: 'warning' })
    const res = await cancelPendingCommands(currentDevice.value.id, ids)
    if (res.ok) {
      ElMessage.success(`已取消 ${res.cancelled} 条命令`)
      await loadPendingCommands()
    }
  } catch {
    // 用户取消确认
  }
}

function onPendingSelectionChange(rows: PendingCommand[]) {
  pendingSelected.value = rows
}

function pendingStatusTag(status: string) {
  if (status === 'pending') return 'warning'
  if (status === 'delivered') return 'success'
  return 'info'
}

function pendingStatusLabel(status: string) {
  if (status === 'pending') return '待发'
  if (status === 'delivered') return '已送达'
  return '已过期'
}

// ============ Quick Actions (selection-aware) ============
// 选中数 = 用户显式勾选数量；effective 数 = 实际下发目标
// 未选任何设备时 fallback 到全部在线设备（用户预期：默认对所有设备下发）。
// 兜底展开经 commandTargetIds：大屏默认排除（bigscreen_default_include 偏好可改），
// 显式勾选/右键单选不受影响。
const qaSelectedCount = computed(() => devicesStore.selectedIds.length)
const qaEffectiveIds = computed<string[]>(() =>
  devicesStore.selectedIds.length > 0
    ? [...devicesStore.selectedIds]
    : devicesStore.commandTargetIds(devicesStore.onlineDevices)
)
const qaEffectiveCount = computed(() => qaEffectiveIds.value.length)
const qaNoEffective = computed(() => qaEffectiveCount.value === 0)

function clearSelection() {
  devicesStore.selectedIds = []
}

function qaSummarize(results?: Record<string, { ok: boolean }>) {
  const values = Object.values(results || {})
  const okCount = values.filter(v => Boolean(v.ok)).length
  return { okCount, failCount: values.length - okCount }
}

function qaSelectedIds() {
  return qaEffectiveIds.value.slice()
}

// --- 电源 ---
// 开机（网络唤醒）：仅服务端处于本地局域网模式时显示。
// 目标与其它快捷操作相反：显式勾选 → 勾选设备；未勾选 → 服务端解析为当前用户可见的全部离线设备。
const wolAvailable = ref(false)
const qaWaking = ref(false)

async function refreshWolStatus() {
  try {
    const res = await getWolStatus()
    wolAvailable.value = Boolean(res?.available)
  } catch {
    wolAvailable.value = false
  }
}

async function qaWake() {
  const ids = [...devicesStore.selectedIds]
  const label = ids.length > 0 ? `选中的 ${ids.length} 台设备` : '所有离线设备'
  try {
    await ElMessageBox.confirm(`向${label}发送开机（网络唤醒）指令？`, '开机', { type: 'info' })
  } catch { return }
  qaWaking.value = true
  try {
    const res = await wakeDevices(ids, false)
    const noMac = res.skipped_no_mac?.length || 0
    const online = res.skipped_online?.length || 0
    if (res.queued > 0) {
      const eta = res.est_seconds > 0 ? `（分批发送约 ${res.est_seconds} 秒）` : ''
      ElMessage.success(`已向 ${res.queued} 台发送开机指令${eta}，约 1–2 分钟内上线`)
    } else {
      ElMessage.warning('没有可唤醒的设备')
    }
    if (noMac > 0 || online > 0) {
      const parts: string[] = []
      if (noMac > 0) parts.push(`${noMac} 台缺少网卡信息（需先正常开机并连接一次服务端）`)
      if (online > 0) parts.push(`${online} 台已在线，已跳过`)
      useNotificationsStore().pushNotice({
        kind: 'system',
        severity: 'info',
        title: '开机唤醒说明',
        text: parts.join('；'),
        cta: '知道了',
        dedupeKey: 'wol-skip',
        forceToast: true,
        persistLocal: true,
      })
    }
  } catch (e: any) {
    if (e?.response?.status === 409) {
      wolAvailable.value = false
      ElMessage.error('服务端不在局域网模式，无法开机')
    } else {
      ElMessage.error('开机指令发送失败')
    }
  } finally {
    qaWaking.value = false
  }
}

// 关机/重启对话框
const qaPowerDialog = reactive({
  visible: false,
  action: 'shutdown' as 'shutdown' | 'restart',
  mode: 'delay' as 'immediate' | 'delay',
  delay: 60,
  reason: '',
  submitting: false,
})

function qaShutdown() {
  if (qaNoEffective.value) return
  qaPowerDialog.action = 'shutdown'
  qaPowerDialog.mode = 'delay'
  qaPowerDialog.delay = 60
  qaPowerDialog.reason = ''
  qaPowerDialog.visible = true
}

function qaRestart() {
  if (qaNoEffective.value) return
  qaPowerDialog.action = 'restart'
  qaPowerDialog.mode = 'delay'
  qaPowerDialog.delay = 60
  qaPowerDialog.reason = ''
  qaPowerDialog.visible = true
}

async function qaPowerSubmit() {
  const ids = qaSelectedIds()
  if (ids.length === 0) { qaPowerDialog.visible = false; return }
  const isShutdown = qaPowerDialog.action === 'shutdown'
  const label = isShutdown ? '关机' : '重启'
  const delay = qaPowerDialog.mode === 'immediate' ? 0 : Math.max(0, Math.min(3600, Math.floor(qaPowerDialog.delay || 0)))
  const reason = qaPowerDialog.reason.trim().slice(0, 500)
  qaPowerDialog.submitting = true
  try {
    const fn = isShutdown ? shutdownDevices : restartDevices
    const res = await fn(ids, delay, reason || undefined)
    const { okCount } = qaSummarize(res.results)
    const delayText = delay === 0 ? '立即' : `${delay} 秒后`
    ElMessage.success(`${label}命令已发送 (${okCount})，${delayText}执行`)
    qaPowerDialog.visible = false
  } catch {
    ElMessage.error(`${label}命令发送失败`)
  } finally {
    qaPowerDialog.submitting = false
  }
}

async function qaCancelShutdown() {
  if (qaNoEffective.value) return
  const ids = qaSelectedIds()
  try {
    await ElMessageBox.confirm(`取消 ${ids.length} 台设备上待执行的关机/重启？`, '取消关机/重启', { type: 'info' })
  } catch { return }
  try {
    const res = await cancelShutdown(ids)
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`取消命令已发送 (${okCount})`)
  } catch { ElMessage.error('取消命令发送失败') }
}

async function qaLogout() {
  if (qaNoEffective.value) return
  const ids = qaSelectedIds()
  try {
    await ElMessageBox.confirm(`确定要注销 ${ids.length} 台设备？`, '确认注销', { type: 'warning' })
  } catch { return }
  try {
    const res = await logoutDevices(ids)
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`注销命令已发送 (${okCount})`)
  } catch { ElMessage.error('注销命令发送失败') }
}

async function qaSleep() {
  if (qaNoEffective.value) return
  try {
    const res = await sleepDevices(qaSelectedIds())
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`睡眠命令已发送 (${okCount})`)
  } catch { ElMessage.error('睡眠命令发送失败') }
}

// --- 输入 ---
async function qaLockInput() {
  if (qaNoEffective.value) return
  try {
    const res = await lockInput(qaSelectedIds())
    if (!res.ok) { ElMessage.error(res.error || '失败'); return }
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`键鼠锁定已发送 (${okCount})`)
  } catch { ElMessage.error('键鼠锁定发送失败') }
}

async function qaUnlockInput() {
  if (qaNoEffective.value) return
  try {
    const res = await unlockInput(qaSelectedIds())
    if (!res.ok) { ElMessage.error(res.error || '失败'); return }
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`键鼠解锁已发送 (${okCount})`)
  } catch { ElMessage.error('键鼠解锁发送失败') }
}

async function qaLockDesktop() {
  if (qaNoEffective.value) return
  try {
    const res = await lockDesktop(qaSelectedIds())
    if (!res.ok) { ElMessage.error(res.error || '失败'); return }
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`锁定到桌面已发送 (${okCount})`)
  } catch { ElMessage.error('锁定到桌面发送失败') }
}

async function qaUnlockDesktop() {
  if (qaNoEffective.value) return
  try {
    const res = await unlockDesktop(qaSelectedIds())
    if (!res.ok) { ElMessage.error(res.error || '失败'); return }
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`取消桌面锁定已发送 (${okCount})`)
  } catch { ElMessage.error('取消桌面锁定发送失败') }
}

async function qaBlockHotkeys() {
  if (qaNoEffective.value) return
  try {
    const res = await blockHotkeys(qaSelectedIds())
    if (!res.ok) { ElMessage.error(res.error || '失败'); return }
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`屏蔽系统热键已发送 (${okCount})`)
  } catch { ElMessage.error('屏蔽系统热键发送失败') }
}

async function qaUnblockHotkeys() {
  if (qaNoEffective.value) return
  try {
    const res = await unblockHotkeys(qaSelectedIds())
    if (!res.ok) { ElMessage.error(res.error || '失败'); return }
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`恢复系统热键已发送 (${okCount})`)
  } catch { ElMessage.error('恢复系统热键发送失败') }
}

// --- 网页 / 按键 ---
// 「打开网页」改用共享组件 OpenWebpage（网址库 + 锁定全屏 + 批量 + 收回），
// 历史记录由组件内部维护（同一 localStorage key）。这里只管弹窗开关。
const qaOpenUrlDialog = ref(false)

// 「发送按键」改用共享组件 SendKeys（原生输入注入，含快捷键/自定义组合/键入文字）。
const qaSendKeysDialog = ref(false)

// --- 音量 ---
const qaVolumeLevel = ref(50)

async function qaMute() {
  if (qaNoEffective.value) return
  try {
    const res = await sendVolumeCommand(qaSelectedIds(), 'mute')
    const { okCount, failCount } = qaSummarize(res.results)
    if (failCount) ElMessage.warning(`静音: ${okCount} 成功, ${failCount} 失败`)
    else ElMessage.success(`静音命令已发送 (${okCount})`)
  } catch { ElMessage.error('静音命令发送失败') }
}

async function qaUnmute() {
  if (qaNoEffective.value) return
  try {
    const res = await sendVolumeCommand(qaSelectedIds(), 'unmute')
    const { okCount, failCount } = qaSummarize(res.results)
    if (failCount) {
      const firstErr = Object.values(res.results || {}).find(r => !r.ok && r.error)?.error
      ElMessage.warning(`取消静音: ${okCount} 成功, ${failCount} 失败${firstErr ? `（${firstErr}）` : ''}`)
    } else ElMessage.success(`取消静音命令已发送 (${okCount})`)
  } catch { ElMessage.error('取消静音命令发送失败') }
}

async function qaSetVolume() {
  if (qaNoEffective.value) return
  try {
    const res = await sendVolumeCommand(qaSelectedIds(), 'set', qaVolumeLevel.value)
    const { okCount, failCount } = qaSummarize(res.results)
    if (failCount) ElMessage.warning(`设定音量: ${okCount} 成功, ${failCount} 失败`)
    else ElMessage.success(`音量已设定为 ${qaVolumeLevel.value}% (${okCount})`)
  } catch { ElMessage.error('设定音量命令发送失败') }
}

// --- 锁定约束（合并语义 + 状态回显） ---
const qaLockStates = ref<Record<string, VolumeLockState>>({})
const qaLockStatusLoading = ref(false)
const qaMuteLockChoice = ref<'none' | 'muted' | 'unmuted' | ''>('')

// 抽取目标设备的锁状态做汇总显示（未选时 fallback 到全部在线）
const volLockSummary = computed(() => {
  const ids = qaEffectiveIds.value
  if (ids.length === 0) {
    return {
      volume: { text: '—', tagType: 'info' as const, anyLocked: false },
      mute: { text: '—', tagType: 'info' as const, anyLocked: false },
    }
  }
  const states = ids.map(id => qaLockStates.value[id] || {})
  // 音量
  const volumes = states.map(s => (s.volume ?? null))
  const volLockedCount = volumes.filter(v => v !== null).length
  let volText: string
  let volTag: 'info' | 'warning' | 'success' = 'info'
  if (volLockedCount === 0) {
    volText = '未锁'
  } else if (volLockedCount < ids.length) {
    volText = `${volLockedCount}/${ids.length} 台已锁`
    volTag = 'warning'
  } else {
    const uniq = Array.from(new Set(volumes.map(v => v as number)))
    volText = uniq.length === 1 ? `全部锁在 ${uniq[0]}%` : `已锁（值不一致）`
    volTag = uniq.length === 1 ? 'success' : 'warning'
  }
  // 静音
  const mutes = states.map(s => (s.mute ?? null))
  const muteLockedCount = mutes.filter(m => m !== null).length
  let muteText: string
  let muteTag: 'info' | 'warning' | 'success' = 'info'
  if (muteLockedCount === 0) {
    muteText = '未锁'
  } else if (muteLockedCount < ids.length) {
    muteText = `${muteLockedCount}/${ids.length} 台已锁`
    muteTag = 'warning'
  } else {
    const uniq = Array.from(new Set(mutes.map(m => String(m))))
    if (uniq.length === 1) {
      muteText = mutes[0] ? '全部保持静音' : '全部禁止静音'
      muteTag = 'success'
    } else {
      muteText = '已锁（策略不一致）'
      muteTag = 'warning'
    }
  }
  return {
    volume: { text: volText, tagType: volTag, anyLocked: volLockedCount > 0 },
    mute: { text: muteText, tagType: muteTag, anyLocked: muteLockedCount > 0 },
  }
})

// 根据当前目标设备的静音约束算出 radio 应当选中哪个（不一致时显示为空）
watch(volLockSummary, () => {
  const ids = qaEffectiveIds.value
  if (ids.length === 0) { qaMuteLockChoice.value = ''; return }
  const mutes = ids.map(id => qaLockStates.value[id]?.mute ?? null)
  const uniq = Array.from(new Set(mutes.map(m => String(m))))
  if (uniq.length !== 1) { qaMuteLockChoice.value = ''; return }
  const v = mutes[0]
  qaMuteLockChoice.value = v === null ? 'none' : (v ? 'muted' : 'unmuted')
}, { immediate: true })

async function qaRefreshLockStatus() {
  const ids = qaSelectedIds()
  if (ids.length === 0) return
  qaLockStatusLoading.value = true
  try {
    const res = await getVolumeLockStatus(ids)
    qaLockStates.value = { ...qaLockStates.value, ...(res.states || {}) }
  } catch { /* ignore */ }
  finally { qaLockStatusLoading.value = false }
}

// 目标设备变化时自动拉一次状态（去抖）
let qaLockRefreshTimer: number | null = null
watch(qaEffectiveIds, () => {
  if (qaLockRefreshTimer !== null) window.clearTimeout(qaLockRefreshTimer)
  qaLockRefreshTimer = window.setTimeout(() => { qaRefreshLockStatus() }, 250)
})

function qaMergeStatesFromResponse(states?: Record<string, VolumeLockState>) {
  if (!states) return
  qaLockStates.value = { ...qaLockStates.value, ...states }
}

async function qaLockVolume() {
  if (qaNoEffective.value) return
  try {
    const res = await lockVolume(qaSelectedIds(), qaVolumeLevel.value)
    qaMergeStatesFromResponse(res.states)
    const { okCount, failCount } = qaSummarize(res.results)
    if (failCount) ElMessage.warning(`锁定音量: ${okCount} 成功, ${failCount} 失败`)
    else ElMessage.success(`已锁定音量为 ${qaVolumeLevel.value}% (${okCount})`)
  } catch { ElMessage.error('锁定音量失败') }
}

async function qaApplyMuteLockChoice(val: 'none' | 'muted' | 'unmuted') {
  if (qaNoEffective.value) return
  try {
    let res
    if (val === 'none') {
      res = await unlockMuteOnly(qaSelectedIds())
    } else {
      res = await lockVolume(qaSelectedIds(), undefined, val === 'muted')
    }
    qaMergeStatesFromResponse(res.states)
    const { okCount, failCount } = qaSummarize(res.results)
    const label = val === 'none' ? '解锁静音' : (val === 'muted' ? '锁定静音' : '禁止静音')
    if (failCount) ElMessage.warning(`${label}: ${okCount} 成功, ${failCount} 失败`)
    else ElMessage.success(`${label} (${okCount})`)
  } catch { ElMessage.error('操作失败'); qaRefreshLockStatus() }
}

async function qaUnlockVolumeOnly() {
  if (qaNoEffective.value) return
  try {
    const res = await unlockVolumeOnly(qaSelectedIds())
    qaMergeStatesFromResponse(res.states)
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`已解锁音量 (${okCount})`)
  } catch { ElMessage.error('解锁音量失败') }
}

async function qaUnlockAll() {
  if (qaNoEffective.value) return
  try {
    const res = await unlockVolume(qaSelectedIds())
    qaMergeStatesFromResponse(res.states)
    const { okCount } = qaSummarize(res.results)
    ElMessage.success(`已全部解锁 (${okCount})`)
  } catch { ElMessage.error('解锁失败') }
}

// --- 设备限制 ---
const {
  items: qaRestrictionItems,
  loading: qaRestrictionStatusLoading,
  refresh: qaRefreshRestrictionStatus,
  invalidate: qaInvalidateRestrictionStatus,
} = useRestrictionStatus(qaEffectiveIds)

let qaRestrictionRefreshTimer: ReturnType<typeof setTimeout> | undefined
function qaScheduleRestrictionRefresh() {
  clearTimeout(qaRestrictionRefreshTimer)
  qaInvalidateRestrictionStatus()
  qaRestrictionRefreshTimer = setTimeout(() => { void qaRefreshRestrictionStatus() }, 250)
}
// 比较目标内容，避免设备列表定时刷新导致重复查询所有客户端。
watch(() => JSON.stringify(qaEffectiveIds.value), qaScheduleRestrictionRefresh, { immediate: true })
onActivated(qaScheduleRestrictionRefresh)
function qaStopRestrictionRefresh() {
  clearTimeout(qaRestrictionRefreshTimer)
  qaInvalidateRestrictionStatus()
}
onDeactivated(qaStopRestrictionRefresh)
onBeforeUnmount(qaStopRestrictionRefresh)

async function qaRestriction(key: string, lock: boolean) {
  if (qaNoEffective.value) return
  const label = qaRestrictionItems.value.find(r => r.key === key)?.label || key
  try {
    const res = await setRestrictions(qaSelectedIds(), { [key]: lock })
    const { okCount, failCount } = qaSummarize(res.results)
    if (!res.ok || failCount) ElMessage.warning(`${label}: ${okCount} 台已下发，${failCount} 台失败`)
    else ElMessage.success(`${label} ${lock ? '锁定' : '解锁'}命令已下发`)
    qaScheduleRestrictionRefresh()
  } catch { ElMessage.error(`${label} ${lock ? '锁定' : '解锁'}失败`) }
}

</script>

<style scoped lang="scss">
.dashboard {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.qa-openurl-target {
  margin-bottom: 12px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

// Stat cards
.stat-card {
  display: flex;
  align-items: center;
  gap: 16px;
}

.stat-icon {
  width: 56px;
  height: 56px;
  border-radius: 12px;
  display: flex;
  align-items: center;
  justify-content: center;

  &.online { background: rgba(57, 217, 138, 0.15); color: var(--success); }
  &.total { background: rgba(76, 201, 240, 0.15); color: var(--accent); }
  &.rules { background: rgba(255, 204, 102, 0.15); color: var(--warning); }
  &.keywords { background: rgba(255, 93, 93, 0.15); color: var(--danger); }
}

.stat-info {
  .stat-value {
    font-size: 28px;
    font-weight: 600;
    color: var(--text-primary);
  }
  .stat-label {
    font-size: 13px;
    color: var(--text-muted);
    margin-top: 4px;
  }
}

// Card header (el-card legacy + UiCard .card-hd pattern)
.card-header,
.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  width: 100%;
  flex-wrap: wrap;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.stream-tag {
  font-size: 11px;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ha-label {
  margin: 0 2px;
}

.lock-gear-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.lock-gear-wrap .gear-badge {
  position: absolute;
  right: -5px;
  bottom: -4px;
  font-size: 9px;
  background: var(--el-bg-color);
  border-radius: 50%;
}

// 布局设置弹层
.layout-pop {
  display: flex;
  flex-direction: column;
  gap: 12px;

  .lp-row {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  .lp-label {
    width: 64px;
    flex-shrink: 0;
    font-size: 13px;
    color: var(--text-muted);
  }

  .lp-hint {
    font-size: 12px;
    color: var(--text-muted);
  }

  .lp-actions {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    padding-top: 4px;
    border-top: 1px solid var(--border-color);
  }
}

// Device Grid
.device-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  gap: 12px;
  max-height: 600px;
  overflow-y: auto;
  padding: 4px;
  position: relative;
  user-select: none;
}

.device-grid-empty {
  grid-column: 1 / -1;
  justify-self: stretch;
}

// 排列模式：卡片可拖拽手摆
.device-grid.arrange-mode {
  .device-card {
    cursor: grab;
    border-style: dashed;
    border-color: var(--border-color);

    &:active { cursor: grabbing; }

    &.dragging {
      opacity: 0.4;
    }

    &.drag-over {
      border-color: var(--accent);
      border-style: solid;
      box-shadow: 0 0 0 2px var(--accent-soft);
    }
  }
}

.device-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 8px 8px 8px;
  border-radius: 8px;
  border: 2px solid transparent;
  background: var(--bg-hover);
  cursor: pointer;
  transition: all 0.2s;
  user-select: none;

  &:hover {
    border-color: var(--border-color);
    transform: translateY(-1px);
  }

  &.selected {
    border-color: var(--accent);
    background: rgba(76, 201, 240, 0.08);
  }

  &.offline {
    opacity: 0.55;
  }
}

.device-screen {
  width: 100%;
  aspect-ratio: 16 / 9;
  border-radius: 4px;
  background: var(--bg-dark);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 6px;
  overflow: hidden;
  position: relative;

  .screen-on { color: var(--accent); }
  .screen-off { color: var(--text-muted); }

}

.card-select-check {
  position: absolute;
  top: 4px;
  left: 4px;
  z-index: 4;
  height: auto;
  padding: 2px 4px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--surface) 85%, transparent);
}

.mobile-grid-select-bar {
  margin-bottom: 8px;
}

.device-thumbnail {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.device-label {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  justify-content: center;
}

.device-name {
  font-size: 12px;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 120px;
}

.device-meta-row {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  margin-top: 2px;
}

.device-ip {
  font-size: 10px;
  color: var(--text-muted);
}

.wv2-fallback-badge {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  font-weight: 600;
  background: var(--el-color-warning-light-9, #fdf6ec);
  color: var(--el-color-warning-dark-2, #b88230);
  border: 1px solid var(--el-color-warning-light-5, #f3d19e);
  white-space: nowrap;
}

.battery-badge {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  font-weight: 600;
  background: var(--el-fill-color-light, #f0f0f0);
  color: var(--text-secondary, #606266);
  white-space: nowrap;

  &.battery-low {
    background: var(--el-color-danger-light-9, #fef0f0);
    color: var(--el-color-danger, #f56c6c);
    animation: battery-pulse 1.5s ease-in-out infinite;
  }

  &.battery-charging {
    background: var(--el-color-success-light-9, #f0f9eb);
    color: var(--el-color-success, #67c23a);
  }
}

@keyframes battery-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.5; }
}

// (Dialog sizing lives in the unscoped style block below —
//  el-dialog is teleported to <body>, so scoped :deep() cannot reach it.)

// Selection rectangle (viewport-fixed so drag works across the whole page)
.selection-rect {
  position: fixed;
  border: 1px solid var(--accent);
  background: rgba(76, 201, 240, 0.15);
  pointer-events: none;
  z-index: 2000;
}


// Quick Actions (selection-aware) — 分组列表式排版：每段一行，发丝线分隔，标签右对齐
.quick-actions-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}

.qa-panel {
  display: flex;
  flex-direction: column;

  &.qa-disabled {
    opacity: 0.78;
  }
}

.qa-row {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  padding: 12px 0;

  & + .qa-row {
    border-top: 1px solid var(--border-color);
  }

  &:first-child { padding-top: 2px; }
  &:last-child { padding-bottom: 2px; }
}

.qa-row-title {
  width: 64px;
  flex-shrink: 0;
  text-align: right;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.5px;
  color: var(--text-muted);
  align-self: flex-start;
  padding-top: 6px;
}

.qa-row-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  flex: 1;
  min-width: 0;
}

// 配对开关：小标签 + 按钮组（键鼠/桌面/热键）
.qa-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
}

.qa-toggle-label {
  font-size: 12px;
  color: var(--text-muted);
}

.qa-volume-actions {
  align-items: center;
}

.qa-volume-slider {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 4px;
}

.qa-lock-actions {
  gap: 10px 12px;
}

.qa-lock-group {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
  background: var(--bg-hover);
  border: 1px solid var(--border-color);
  border-radius: 8px;
}

.qa-lock-label {
  font-size: 12px;
  color: var(--text-muted);
  font-weight: 600;
}

.qa-lock-tag {
  min-width: 72px;
  justify-content: center;
  font-variant-numeric: tabular-nums;
}

.qa-lock-tail {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
}

// 设备限制：作为「限制」行的 actions 网格铺满整行
.qa-row-restrict {
  align-items: flex-start;
}

.qa-restriction-item {
  flex-wrap: wrap;
  max-width: 100%;
  justify-content: flex-start;

  .el-button-group {
    display: inline-flex;
    flex-shrink: 0;
  }
}

// Legacy `.action-grid` / `.action-card` 仅保留给上文 Row-2 的 `.action-icon` 颜色类复用
.action-icon {
  &.primary { color: var(--accent); }
  &.warning { color: var(--warning); }
  &.success { color: var(--success); }
  &.danger { color: var(--danger); }
  &.accent { color: var(--accent); }
  &.muted-icon { color: var(--text-muted); }
}

// Group List
.group-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 16px;
}

.group-item {
  .group-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 6px;
  }
  .group-name {
    font-size: 14px;
    color: var(--text-primary);
    font-weight: 500;
  }
  .group-count {
    font-size: 12px;
    color: var(--text-muted);
  }
}

.muted {
  color: var(--text-muted);
  font-size: 12px;
}

// 设备管理表格里的设备名单元格（带图标的横向布局）
:deep(.el-table) .device-name {
  display: flex;
  align-items: center;
  gap: 8px;
  max-width: none;

  .el-icon {
    color: var(--accent);
    flex-shrink: 0;
  }
}

// 移动端设备卡片列表
.device-card-list {
  display: flex;
  flex-direction: column;
}

.mobile-select-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 0 8px;
  gap: 8px;
}

// Context Menu 样式已迁移到 ContextMenu.vue + styles/index.scss (全局)

// Device Detail Drawer
.detail-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.detail-image-wrap {
  position: relative;
  width: 100%;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  background: #1a1a2e;
}

.detail-live-badge {
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 1;
  padding: 2px 8px;
  border-radius: 4px;
  background: #e53935;
  color: #fff;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.5px;
  animation: live-pulse 2s ease-in-out infinite;
}

@keyframes live-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.6; }
}

.detail-img {
  width: 100%;
  display: block;
}

.detail-placeholder {
  width: 100%;
  aspect-ratio: 16 / 9;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  font-size: 14px;
}

.detail-info {
  margin-top: 4px;
}

.detail-actions {
  display: flex;
  gap: 8px;
}

.detail-hires {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  padding: 8px;
}

.detail-monitors {
  margin-top: 8px;
}

.detail-processes {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--border-color);
}

.detail-processes-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;

  .section-title {
    font-size: 13px;
    font-weight: 600;
    color: var(--text-primary);
  }

  .section-actions {
    display: flex;
    gap: 4px;
    align-items: center;
  }
}

// Responsive
@media (max-width: 900px) {
  .dashboard {
    gap: 10px;
  }

  .stat-card {
    gap: 10px;
  }

  .stat-icon {
    width: 42px;
    height: 42px;
    border-radius: 10px;

    .el-icon {
      font-size: 20px !important;
    }
  }

  .stat-info {
    .stat-value {
      font-size: 22px;
    }

    .stat-label {
      font-size: 11px;
    }
  }

  .device-grid {
    grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
    gap: 8px;
    max-height: 400px;
  }

  .device-card {
    padding: 6px 4px 6px;
  }

  .qa-row {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    padding: 10px 0;
  }

  .qa-row-title {
    width: auto;
    text-align: left;
    align-self: stretch;
    padding-top: 0;
  }

  .qa-lock-tail {
    margin-left: 0;
  }

  .group-list {
    grid-template-columns: 1fr;
    gap: 10px;
  }
}

/* 发消息对话框：图片列表 + 窗口选项 */
.msg-images {
  width: 100%;
}

.msg-images-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.msg-images-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.msg-images-list {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 10px;
}

.msg-size-tag {
  width: 100%;
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-text-color-secondary);

  &.msg-size-warning {
    color: var(--el-color-warning);
  }

  &.msg-size-danger {
    color: var(--el-color-danger);
    font-weight: 600;
  }

  .msg-size-danger-hint {
    font-weight: 600;
  }
}

.msg-image-item {
  width: 96px;

  img {
    width: 96px;
    height: 72px;
    object-fit: cover;
    border-radius: 6px;
    border: 1px solid var(--el-border-color);
    display: block;
  }

  .msg-image-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 12px;
    color: var(--el-text-color-secondary);
    margin-top: 2px;
  }
}

.msg-window-opts {
  width: 100%;

  .msg-noclose-hint {
    font-size: 12px;
    color: var(--el-color-warning);
    line-height: 1.5;
  }
}
</style>

<style lang="scss">
/* Applied to <body> during an active box-selection drag so no text
   (including outside .dashboard) can be inadvertently selected. */
body.box-selecting-active,
body.box-selecting-active * {
  user-select: none !important;
  -webkit-user-select: none !important;
}

/* Remote-control dialog — force a tall, rectangular body that fills the viewport.
   Rules live outside the scoped block because el-dialog teleports to <body>. */
.el-dialog.remote-control-dialog {
  height: 94vh !important;
  height: 94dvh !important;
  max-height: 94vh !important;
  max-height: 94dvh !important;
  margin-top: 3vh !important;
  margin-top: 3dvh !important;
  margin-bottom: 3vh !important;
  margin-bottom: 3dvh !important;
  display: flex !important;
  flex-direction: column;
  overflow: hidden;

  .el-dialog__header {
    flex: 0 0 auto;
  }
  .el-dialog__body {
    flex: 1 1 auto;
    padding: 0;
    overflow: hidden;
    min-height: 0;
  }
}

@media (max-width: 900px) {
  .detail-device-drawer.el-drawer {
    width: 100% !important;
    max-width: 100vw !important;
  }
  .detail-device-drawer .el-drawer__body {
    padding: 12px 12px calc(16px + env(safe-area-inset-bottom, 0px));
    overflow-x: hidden;
  }
}
</style>
