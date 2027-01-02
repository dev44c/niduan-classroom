<!--
  单设备指挥台面板（仪表盘点击设备后右侧抽屉的内容）。

  布局（自上而下的单列流，画面优先）：
    · 顶部融入式 header：身份(头像/学生名/在线/电量) + 实时活动(前台程序/最近网址)
      + 考试·举手·求助·未读徽标 + 关闭按钮。无卡片背景，仅底部分隔线。
    · 一体化屏幕舞台 + 控制底坞：固定 16:9 尺寸零跳动，方案 A 三态模式切换（仅观看/协同控制/独占控制）+ 高频工具。
    · 操作轨道：约束(状态开关)/电源/声音/引导上网/系统限制，横向 grid 分组。
    · 进程管理：底部占满宽度（复用 ProcessPanel）。

  说明：在具备远程桌面授权且设备在线时，大画面直连只读 WebRTC 实时流，切入控制模式时
  原地切换 controlMode 且保留同一抽屉视口，消除重复工具栏与画面大小跳动。
-->
<template>
  <div v-if="device" class="dcp">
    <!-- ===== 顶部融入式 header ===== -->
    <header class="dcp-head">
      <div class="dcp-head-main">
        <div class="dcp-avatar">{{ avatarText }}</div>
        <div class="dcp-id-text">
          <div class="dcp-name-row">
            <span class="dcp-name">{{ friendlyName }}</span>
            <el-tag :type="device.online ? 'success' : 'info'" size="small" effect="dark" round>
              {{ device.online ? '在线' : '离线' }}
            </el-tag>
            <el-tag v-if="isLoginScreen" type="warning" size="small" effect="plain" round>
              无人登录(登录屏)
            </el-tag>
            <el-tooltip
              v-if="device.webview2_available != null"
              :content="webview2Tooltip(device)"
              placement="bottom"
              :show-after="150"
            >
              <el-tag
                :type="webview2TagType(device)"
                size="small"
                effect="plain"
                round
              >
                {{ device.webview2_available === false ? '缺 WebView2 · 自绘降级' : webview2ShortLabel(device) }}
              </el-tag>
            </el-tooltip>
            <span
              v-if="device.battery_has && (device.battery_percent ?? -1) >= 0"
              class="dcp-battery"
              :class="{ low: (device.battery_percent ?? 0) < 30 && !device.battery_plugged }"
            >
              <el-icon><Lightning v-if="device.battery_plugged" /></el-icon>{{ device.battery_percent }}%
            </span>
          </div>
          <div class="dcp-sub">
            <span>{{ deviceIdent }}</span>
            <span class="dot">·</span>
            <span>{{ device.group_name || '未分组' }}</span>
            <span v-if="device.ip" class="dot">·</span>
            <span v-if="device.ip">{{ device.ip }}</span>
            <span v-if="device.os_info" class="dot">·</span>
            <span v-if="device.os_info" class="os">{{ device.os_info }}</span>
          </div>
        </div>
        <el-button class="dcp-close" text circle @click="$emit('close')">
          <el-icon :size="18"><Close /></el-icon>
        </el-button>
      </div>

      <!-- 实时活动：前台程序 + 最近访问网址 -->
      <div class="dcp-activity">
        <div class="act-item" :title="foregroundFull">
          <el-icon class="act-ic"><Monitor /></el-icon>
          <template v-if="device.foreground_app || device.foreground_title">
            <span class="act-app">{{ device.foreground_app || '前台窗口' }}</span>
            <span v-if="device.foreground_title" class="act-detail">{{ device.foreground_title }}</span>
          </template>
          <span v-else class="act-empty">前台程序未知</span>
          <span v-if="foregroundRel" class="act-time">{{ foregroundRel }}</span>
        </div>
        <div v-if="hasNetguard" class="act-item" :title="recentUrl">
          <el-icon class="act-ic"><Connection /></el-icon>
          <span v-if="isLoginScreen" class="act-empty">无人登录，暂不可用</span>
          <span v-else-if="recentLoading" class="act-empty">读取最近网址…</span>
          <span v-else-if="recentUrl" class="act-url">{{ recentUrl }}</span>
          <span v-else class="act-empty">无最近访问记录</span>
        </div>
      </div>
    </header>

    <!-- ===== 一体化屏幕舞台 + 零跳动控制底坞 ===== -->
    <div class="dcp-screen-deck" :data-mode="remoteControlMode">
      <div class="dcp-screen">
        <template v-if="useLiveRemotePreview && device.online">
          <RemoteDesktop
            ref="rdRef"
            :device-id="device.id"
            :device-name="friendlyName"
            :computer-name="device.name || ''"
            embed
            autoconnect
            :initial-control-mode="desiredControlMode"
            :initial-clipboard="false"
            :drawer-preview="true"
            :poster-url="currentImage"
            :silent-connect-toast="true"
            @state-change="onRemoteStateChange"
            @webrtc-failed="onRemoteWebrtcFailed"
          />
        </template>
        <template v-else>
          <LiveScreenFrame v-if="currentImage" class="dcp-screen-img" :src="currentImage" fit="contain" alt="screen" />
          <div v-else class="dcp-screen-empty">
            <el-icon :size="36"><Picture /></el-icon>
            <span>{{ device.online ? '正在获取屏幕…' : '设备离线' }}</span>
          </div>
        </template>
      </div>

      <div class="dcp-dock">
        <template v-if="canRemoteDesktop">
          <!-- 三态合一：仅观看 | 协同控制 | 独占控制 -->
          <div class="dcp-mode-seg" role="tablist" aria-label="控制模式切换">
            <button
              v-for="opt in MODE_OPTIONS"
              :key="opt.mode"
              type="button"
              class="dcp-mode-btn"
              :class="{ active: remoteControlMode === opt.mode }"
              :data-mode="opt.mode"
              :disabled="!device.online"
              :title="opt.tip"
              @click="switchControlMode(opt.mode)"
            >
              <el-icon>
                <Lock v-if="opt.mode === 'teacher_only'" />
                <Mouse v-else-if="opt.mode === 'shared'" />
                <View v-else />
              </el-icon>
              <span>{{ opt.label }}</span>
            </button>
          </div>

          <div class="dcp-dock-tools">
            <span v-if="remoteTelemetry" class="dcp-telemetry">{{ remoteTelemetry }}</span>

            <el-dropdown
              trigger="click"
              :disabled="!device.online || !remoteConnected || remoteControlMode === 'view_only'"
              @command="onDockCombo"
            >
              <el-button
                size="small"
                :disabled="!device.online || !remoteConnected || remoteControlMode === 'view_only'"
                :title="remoteControlMode === 'view_only' ? '切换为协同控制或独占控制后可发送组合键' : '发送组合键'"
              >
                <el-icon><Operation /></el-icon>
                <span class="dock-btn-txt">组合键</span>
                <el-icon class="el-icon--right"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item v-for="c in DOCK_COMBOS" :key="c" :command="c">{{ c }}</el-dropdown-item>
                  <el-dropdown-item command="__sas__" divided>Ctrl+Alt+Del</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>

            <el-dropdown
              trigger="click"
              :disabled="!device.online || !remoteConnected"
              @command="onDockTier"
            >
              <el-button size="small" :disabled="!device.online || !remoteConnected" title="切换画面画质">
                <el-icon><VideoCamera /></el-icon>
                <span class="dock-btn-txt">{{ remoteTierLabel }}</span>
                <el-icon class="el-icon--right"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="smooth">流畅（15fps）</el-dropdown-item>
                  <el-dropdown-item command="balanced">均衡（24fps）</el-dropdown-item>
                  <el-dropdown-item command="hd">高清（30fps）</el-dropdown-item>
                  <el-dropdown-item command="ultra">原画（30fps）</el-dropdown-item>
                  <el-dropdown-item command="custom" divided>自定义…</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>

            <el-tooltip content="捕获高清截图" placement="top" :disabled="isMobile">
              <el-button size="small" :icon="Camera" :loading="hiresLoading" :disabled="!device.online" @click="captureScreenshot">
                <span v-if="isMobile" class="dock-btn-txt">截图</span>
              </el-button>
            </el-tooltip>

            <el-button
              v-if="remoteIsTouch && remoteConnected && remoteControlMode !== 'view_only'"
              size="small"
              :type="remoteKbActive ? 'primary' : 'default'"
              plain
              @click="onDockKeyboard"
            >
              键盘
            </el-button>

            <button
              v-if="remoteMode === 'webrtc' && remoteRecording"
              type="button"
              class="dcp-rec-pill"
              :title="remoteRecordingMode ? `正在录制（${remoteRecordingMode}），点击停止并保存` : '点击停止录制并保存'"
              @click="onDockRecording"
            >
              <span class="dcp-rec-dot" />
              <span>REC {{ remoteRecordingText || '录制中' }}</span>
            </button>

            <el-popover
              v-if="!isMobile"
              placement="top-end"
              :width="268"
              trigger="click"
              :popper-options="{ strategy: 'fixed' }"
            >
              <template #reference>
                <el-button size="small" :icon="MoreFilled" title="显示器、剪贴板、声音、录制与更多" />
              </template>
              <div class="dcp-more-pop">
                <div class="dcp-more-row">
                  <span>显示器</span>
                  <template v-if="remoteMonitors.length">
                    <el-select
                      :model-value="remoteSelectedMonitor"
                      size="small"
                      style="width: 150px"
                      :disabled="!remoteConnected || remoteMonitors.length <= 1"
                      @change="onDockMonitorChange"
                    >
                      <el-option v-for="m in remoteMonitors" :key="m.index" :label="m.label" :value="m.index" />
                    </el-select>
                  </template>
                  <el-button v-else size="small" plain :disabled="!device.online" @click="listMonitors">获取显示器</el-button>
                </div>

                <div class="dcp-more-row">
                  <span>双向剪贴板同步</span>
                  <el-switch
                    :model-value="remoteClipboard"
                    size="small"
                    :disabled="!remoteConnected"
                    @change="(v: boolean | string | number) => onDockClipboard(!!v)"
                  />
                </div>

                <div v-if="remoteMode === 'webrtc'" class="dcp-more-row">
                  <span>远端声音</span>
                  <el-switch
                    :model-value="remoteAudio"
                    size="small"
                    :disabled="!remoteConnected"
                    @change="(v: boolean | string | number) => onDockAudio(!!v)"
                  />
                </div>

                <div v-if="remoteMode === 'webrtc'" class="dcp-more-row">
                  <span>录制画面（MP4 / WebM）</span>
                  <el-button
                    size="small"
                    :type="remoteRecording ? 'danger' : 'default'"
                    plain
                    :disabled="!remoteConnected"
                    @click="onDockRecording"
                  >
                    {{ remoteRecording ? `停止 ${remoteRecordingText || '录制'}` : '开始录制' }}
                  </el-button>
                </div>

                <div class="dcp-more-row dcp-more-slider">
                  <span>滚轮速度</span>
                  <el-slider
                    :model-value="remoteScrollSpeed"
                    :min="1"
                    :max="100"
                    :step="1"
                    size="small"
                    style="width: 128px"
                    @change="(v: number | number[]) => onDockScrollSpeed(Array.isArray(v) ? v[0] : v)"
                  />
                </div>

                <div class="dcp-more-actions">
                  <el-button
                    size="small"
                    plain
                    :disabled="!device.online"
                    @click="onDockSwitchProtocol(remoteMode === 'webrtc' ? 'vnc' : 'webrtc')"
                  >
                    {{ remoteMode === 'webrtc' ? '切至 VNC 兼容' : '切至 WebRTC' }}
                  </el-button>
                  <el-button size="small" plain :disabled="!device.online" @click="onDockFileTransfer">
                    投送文件
                  </el-button>
                  <el-button v-if="webrtcFallback" size="small" type="primary" plain :disabled="!device.online" @click="retryLivePreview">
                    重试实时画面
                  </el-button>
                </div>
              </div>
            </el-popover>

            <!-- 移动端不使用悬浮 popover（避免弹层绝对定位重排挤压抽屉），改为抽屉内展开面板 -->
            <el-button
              v-else
              size="small"
              class="dcp-more-mobile-btn"
              :type="mobileMoreOpen ? 'primary' : 'default'"
              :plain="!mobileMoreOpen"
              @click="mobileMoreOpen = !mobileMoreOpen"
            >
              <el-icon><MoreFilled /></el-icon>
              <span class="dock-btn-txt">更多</span>
            </el-button>

            <el-button
              size="small"
              type="primary"
              plain
              :disabled="!device.online || !remoteConnected"
              @click="toggleRemoteFullscreen"
            >
              <el-icon><FullScreen /></el-icon>
              <span class="dock-btn-txt">全屏</span>
            </el-button>
          </div>
        </template>

        <template v-else>
          <div class="dcp-dock-tools">
            <el-button type="primary" size="small" :icon="Camera" :loading="hiresLoading" :disabled="!device.online" @click="captureScreenshot">
              捕获截图
            </el-button>
            <el-button size="small" :disabled="!device.online" @click="listMonitors">
              <el-icon><Monitor /></el-icon>显示器
            </el-button>
          </div>
        </template>
      </div>

      <!-- 仅在用户主动切换为协同/独占控制但连接失败时提示可重试；初始只读失败静默切回高清看屏 -->
      <div v-if="controlRetryState" class="dcp-retry-bar" role="status">
        <span class="dcp-retry-msg">{{ controlRetryState.message }}</span>
        <div class="dcp-retry-actions">
          <el-button size="small" type="warning" @click="retryControlConnect">重试连接</el-button>
          <el-button size="small" text @click="controlRetryState = null">关闭</el-button>
        </div>
      </div>

      <!-- 移动端「更多」内联抽屉托盘（绝不浮动溢出或挤压外层 el-drawer 宽度） -->
      <div v-if="isMobile && mobileMoreOpen && canRemoteDesktop" class="dcp-more-tray">
        <div class="dcp-more-tray-head">
          <span>更多控制与设置</span>
          <el-button size="small" text @click="mobileMoreOpen = false">收起</el-button>
        </div>
        <div class="dcp-more-row">
          <span>显示器</span>
          <template v-if="remoteMonitors.length">
            <el-select
              :model-value="remoteSelectedMonitor"
              size="small"
              style="width: 168px; max-width: 58%"
              :disabled="!remoteConnected || remoteMonitors.length <= 1"
              @change="onDockMonitorChange"
            >
              <el-option v-for="m in remoteMonitors" :key="m.index" :label="m.label" :value="m.index" />
            </el-select>
          </template>
          <el-button v-else size="small" plain :disabled="!device.online" @click="listMonitors">获取显示器</el-button>
        </div>
        <div class="dcp-more-row">
          <span>双向剪贴板同步</span>
          <el-switch
            :model-value="remoteClipboard"
            size="small"
            :disabled="!remoteConnected"
            @change="(v: boolean | string | number) => onDockClipboard(!!v)"
          />
        </div>
        <div v-if="remoteMode === 'webrtc'" class="dcp-more-row">
          <span>远端声音</span>
          <el-switch
            :model-value="remoteAudio"
            size="small"
            :disabled="!remoteConnected"
            @change="(v: boolean | string | number) => onDockAudio(!!v)"
          />
        </div>
        <div v-if="remoteMode === 'webrtc'" class="dcp-more-row">
          <span>录制画面（MP4 / WebM）</span>
          <el-button
            size="small"
            :type="remoteRecording ? 'danger' : 'default'"
            plain
            :disabled="!remoteConnected"
            @click="onDockRecording"
          >
            {{ remoteRecording ? `停止 ${remoteRecordingText || '录制'}` : '开始录制' }}
          </el-button>
        </div>
        <div class="dcp-more-row dcp-more-slider">
          <span>滚轮速度</span>
          <el-slider
            :model-value="remoteScrollSpeed"
            :min="1"
            :max="100"
            :step="1"
            size="small"
            style="flex: 1; max-width: 180px"
            @change="(v: number | number[]) => onDockScrollSpeed(Array.isArray(v) ? v[0] : v)"
          />
        </div>
        <div class="dcp-more-actions">
          <el-button
            size="small"
            plain
            :disabled="!device.online"
            @click="onDockSwitchProtocol(remoteMode === 'webrtc' ? 'vnc' : 'webrtc')"
          >
            {{ remoteMode === 'webrtc' ? '切至 VNC 兼容' : '切至 WebRTC' }}
          </el-button>
          <el-button size="small" plain :disabled="!device.online" @click="onDockFileTransfer">
            投送文件
          </el-button>
          <el-button v-if="webrtcFallback" size="small" type="primary" plain :disabled="!device.online" @click="retryLivePreview">
            重试实时画面
          </el-button>
        </div>
      </div>
    </div>
    <div v-if="monitors.length" class="dcp-monitors">
      <el-table :data="monitors" size="small" border>
        <el-table-column prop="label" label="显示器" />
        <el-table-column prop="width" label="宽" width="64" />
        <el-table-column prop="height" label="高" width="64" />
      </el-table>
    </div>

    <!-- ===== 操作轨道（默认折叠，按需展开，避免占据画面/进程空间） ===== -->
    <el-collapse v-model="railOpen" class="dcp-rail-collapse">
      <el-collapse-item name="ctl">
        <template #title>
          <el-icon class="rail-collapse-ic"><Operation /></el-icon>
          <span class="rail-collapse-title">设备控制</span>
          <span class="rail-collapse-sub">约束 · 电源 · 声音 · 引导上网</span>
        </template>
        <div class="dcp-rail">
          <!-- 内层折叠：①常用组(约束/电源/声音/发送按键) ②引导上网；各自记忆展开态 -->
          <el-collapse v-model="subOpen" class="dcp-sub-collapse">
            <!-- ① 常用组：约束 · 电源 · 声音 · 发送按键（要折都折一起） -->
            <el-collapse-item v-if="hasCoreCtl" name="core">
              <template #title>
                <span class="sub-collapse-title">约束 · 电源 · 声音 · 发送按键</span>
              </template>
              <div class="dcp-rail-inner">
          <!-- 约束（状态开关） -->
          <section v-if="hasLock" class="rail-sec">
            <div class="rail-sec-title">约束</div>
            <div class="rail-sec-body">
              <div class="rail-toggles">
                <div class="rail-toggle">
                  <span>锁屏</span>
                  <el-switch :model-value="!!device.lock_screen" :loading="pending.has('lock_screen')" :disabled="!device.online" @change="(v: boolean | string | number) => toggleLock('screen', !!v)" />
                </div>
                <div class="rail-toggle">
                  <span>锁键鼠</span>
                  <el-switch :model-value="!!device.input_lock" :loading="pending.has('lock_input')" :disabled="!device.online" @change="(v: boolean | string | number) => toggleLock('input', !!v)" />
                </div>
                <div class="rail-toggle">
                  <span>锁定到桌面</span>
                  <el-switch :model-value="!!device.desktop_lock" :loading="pending.has('lock_desktop')" :disabled="!device.online" @change="(v: boolean | string | number) => toggleLock('desktop', !!v)" />
                </div>
                <div class="rail-toggle">
                  <span>屏蔽系统热键</span>
                  <el-switch :model-value="!!device.hotkey_block" :loading="pending.has('lock_hotkey')" :disabled="!device.online" @change="(v: boolean | string | number) => toggleLock('hotkey', !!v)" />
                </div>
              </div>
            </div>
          </section>

          <!-- 电源 -->
          <section v-if="hasSysctl" class="rail-sec">
            <div class="rail-sec-title">电源</div>
            <div class="rail-sec-body">
              <div class="rail-btns">
                <el-button size="small" :disabled="!device.online" :loading="pending.has('power_shutdown')" @click="power('shutdown')">关机</el-button>
                <el-button size="small" :disabled="!device.online" :loading="pending.has('power_restart')" @click="power('restart')">重启</el-button>
                <el-button size="small" :disabled="!device.online" :loading="pending.has('power_logout')" @click="power('logout')">注销</el-button>
                <el-button size="small" :disabled="!device.online" :loading="pending.has('power_sleep')" @click="power('sleep')">睡眠</el-button>
                <el-button size="small" text :disabled="!device.online" :loading="pending.has('power_cancel')" @click="power('cancel')">取消关机</el-button>
              </div>
            </div>
          </section>

          <!-- 声音 -->
          <section v-if="hasSysctl" class="rail-sec">
            <div class="rail-sec-title">声音</div>
            <div class="rail-sec-body">
              <div class="rail-row">
                <el-button size="small" :disabled="!device.online" :loading="pending.has('vol_mute')" @click="volume('mute')">静音</el-button>
                <el-button size="small" :disabled="!device.online" :loading="pending.has('vol_unmute')" @click="volume('unmute')">取消静音</el-button>
                <el-slider v-model="volumeValue" :min="0" :max="100" :disabled="!device.online" size="small" style="flex: 1; min-width: 120px" />
                <el-button size="small" :disabled="!device.online" :loading="pending.has('vol_set')" @click="volume('set')">设为 {{ volumeValue }}%</el-button>
              </div>
            </div>
          </section>

          <!-- 发送按键 -->
          <section v-if="hasSysctl" class="rail-sec">
            <div class="rail-sec-title">发送按键</div>
            <div class="rail-sec-body">
              <div class="rail-btns">
                <el-button size="small" :disabled="!device.online" @click="sendKeyCombo(['f5'], '刷新')">刷新 F5</el-button>
                <el-button size="small" :disabled="!device.online" @click="sendKeyCombo(['escape'], 'Esc')">Esc</el-button>
                <el-button size="small" :disabled="!device.online" @click="sendKeyCombo(['enter'], '回车')">回车</el-button>
                <el-button size="small" :disabled="!device.online" @click="sendKeyCombo(['alt', 'f4'], '关闭窗口')">关闭窗口</el-button>
                <el-button size="small" :disabled="!device.online" @click="sendKeyCombo(['win', 'd'], '显示桌面')">显示桌面</el-button>
              </div>
              <div class="rail-row">
                <el-input v-model="keysInput" size="small" placeholder="键入文本到当前焦点（回车发送）" :disabled="!device.online" @keyup.enter="sendText" />
                <el-button size="small" :disabled="!device.online" :loading="pending.has('send_keys')" @click="sendText">键入</el-button>
              </div>
            </div>
          </section>

              </div>
            </el-collapse-item>

            <!-- ② 引导上网（单独折叠，占满宽度，复用共享组件：网址库 + 锁定全屏 + 批量 + 收回） -->
            <el-collapse-item v-if="hasSysctl" name="web">
              <template #title>
                <span class="sub-collapse-title">引导上网</span>
              </template>
              <div class="dcp-rail-inner">
                <OpenWebpage variant="compact" :targets="webTargets" :target-count="1" />
              </div>
            </el-collapse-item>
          </el-collapse>
        </div>
      </el-collapse-item>
    </el-collapse>

    <!-- ===== 进程管理（底部占满宽度） ===== -->
    <div v-if="hasProcess" class="dcp-proc">
      <div class="rail-title">
        进程管理
        <span class="rail-title-actions">
          <el-button size="small" :disabled="!device.online || isLoginScreen" @click="processRef?.refresh()">
            <el-icon><Refresh /></el-icon>刷新
          </el-button>
          <el-button text type="primary" size="small" :disabled="isLoginScreen" @click="$emit('process-full')">查看全部 →</el-button>
        </span>
      </div>
      <div v-if="isLoginScreen" class="rail-unavailable">无人登录，暂不可用</div>
      <ProcessPanel
        v-else
        ref="processRef"
        :device-id="device.id"
        :sync-device-ids="[device.id]"
        :auto-load="!isLoginScreen"
        variant="compact"
      />
    </div>

    <!-- 高清截图弹窗（捕获截图 → 展示 + 下载，不影响实时画面） -->
    <el-dialog
      v-model="hiresDialog"
      :title="hiresFrame ? `高清截图 · ${hiresFrame.width}×${hiresFrame.height}` : '高清截图'"
      width="80%"
      align-center
      append-to-body
    >
      <div class="hires-body">
        <img v-if="hiresFrame" :src="hiresFrame.image_data_url" class="hires-img" alt="screenshot" />
      </div>
      <template #footer>
        <div class="hires-footer">
          <span v-if="hiresFrame?.captured_at" class="hires-meta">{{ hiresFrame.captured_at }}</span>
          <span class="grow" />
          <el-button @click="hiresDialog = false">关闭</el-button>
          <el-button type="primary" :disabled="!hiresFrame" @click="downloadHires">
            <el-icon><Download /></el-icon>下载
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Monitor, Refresh, Camera, Download, Picture, Connection, Lightning, Close, Operation, FullScreen,
  View, Mouse, Lock, ArrowDown, VideoCamera, MoreFilled,
} from '@element-plus/icons-vue'
import ProcessPanel from '@/components/process/ProcessPanel.vue'
import OpenWebpage from '@/components/device/OpenWebpage.vue'
import LiveScreenFrame from '@/components/screenwatch/LiveScreenFrame.vue'
import RemoteDesktop from '@/views/RemoteDesktop.vue'
import { type ControlMode } from '@/api/remotedesktop'
import { useScreenwatchStore, type ScreenwatchFrame } from '@/stores/screenwatch'
import { useLicenseStore } from '@/stores/license'
import { useAuthStore } from '@/stores/auth'
import { type MonitorInfo } from '@/api/screenwatch'
import { getDeviceAuditLog } from '@/api/netguard'
import { deviceDisplayName, deviceFriendlyName, deviceNameWithId } from '@/api/devices'
import { webview2ShortLabel, webview2TagType, webview2Tooltip } from '@/utils/webview2Status'
import { createLatestRequest } from '@/utils/latestRequest'
import { useIsMobile } from '@/utils/responsive'
import {
  lockScreens, unlockScreens, lockInput, unlockInput,
  lockDesktop, unlockDesktop, blockHotkeys, unblockHotkeys,
} from '@/api/classroom'
import {
  shutdownDevices, restartDevices, logoutDevices, sleepDevices, cancelShutdown,
  sendVolumeCommand, sendKeys as sysctlSendKeys,
} from '@/api/sysctl'
import type { Device } from '@/stores/devices'

const props = defineProps<{ device: Device | null }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'process-full'): void
  (e: 'webrtc-fallback', fallback: boolean): void
  (e: 'webrtc-connected'): void
}>()

const isMobile = useIsMobile(900)

const screenwatchStore = useScreenwatchStore()
const licenseStore = useLicenseStore()
const authStore = useAuthStore()

const processRef = ref<InstanceType<typeof ProcessPanel> | null>(null)
const rdRef = ref<InstanceType<typeof RemoteDesktop> | null>(null)
const hiresFrame = ref<ScreenwatchFrame | null>(null)
const hiresLoading = ref(false)
const hiresDialog = ref(false)
const monitors = ref<MonitorInfo[]>([])
const recentUrl = ref('')
const recentLoading = ref(false)

// 抽屉只读 WebRTC 直连：有 remotedesktop 权限且设备在线时默认启用；失败/超时优雅降级回 screenwatch
const canRemoteDesktop = computed(
  () => licenseStore.hasFeature('remotedesktop') && authStore.hasFeature('remotedesktop'),
)
const remoteControlMode = ref<ControlMode>('view_only')
const desiredControlMode = ref<ControlMode>('view_only')
const controlRetryState = ref<{ mode: ControlMode; message: string } | null>(null)
const mobileMoreOpen = ref(false)
const webrtcFallback = ref(false)
const remoteConnected = ref(false)
const remoteMode = ref<'webrtc' | 'vnc'>('webrtc')
const remoteTierLabel = ref('高清')
const remoteFps = ref<number | null>(null)
const remoteRtt = ref<number | null>(null)
const remoteMonitors = ref<{ index: number; label: string }[]>([])
const remoteSelectedMonitor = ref(1)
const remoteClipboard = ref(false)
const remoteAudio = ref(false)
const remoteRecording = ref(false)
const remoteRecordingText = ref('')
const remoteRecordingMode = ref('')
const remoteScrollSpeed = ref(65)
const remoteKbActive = ref(false)
const remoteIsTouch = ref(false)

const MODE_OPTIONS: Array<{ mode: ControlMode; label: string; tip: string }> = [
  { mode: 'view_only', label: '仅观看', tip: '仅观看实时画面，不向学生端发送键鼠操作' },
  { mode: 'shared', label: '协同控制', tip: '老师与学生共同控制键鼠' },
  { mode: 'teacher_only', label: '独占控制', tip: '仅老师控制，自动锁定学生键鼠' },
]
const DOCK_COMBOS = ['Win', 'Alt+Tab', 'Esc', 'Alt+F4', '任务管理器', 'PrtSc']

const remoteTelemetry = computed(() => {
  if (!remoteConnected.value || remoteMode.value !== 'webrtc') return ''
  const parts: string[] = []
  if (remoteFps.value != null) parts.push(`${remoteFps.value}fps`)
  if (remoteRtt.value != null) parts.push(`${remoteRtt.value}ms`)
  return parts.join(' · ')
})

const useLiveRemotePreview = computed(
  () => !!props.device?.online && canRemoteDesktop.value && !webrtcFallback.value,
)

function onRemoteStateChange(st: {
  connected: boolean
  mode: 'webrtc' | 'vnc'
  controlMode: ControlMode
  tierLabel?: string
  fps?: number | null
  rtt?: number | null
  monitors?: { index: number; label: string }[]
  selectedMonitor?: number
  clipboardEnabled?: boolean
  audioEnabled?: boolean
  recording?: boolean
  recordingStatusText?: string
  recordingModeLabel?: string
  scrollSpeed?: number
  kbActive?: boolean
  isTouch?: boolean
}) {
  const wasConnected = remoteConnected.value
  remoteConnected.value = st.connected
  remoteMode.value = st.mode
  remoteControlMode.value = st.controlMode
  if (st.tierLabel) remoteTierLabel.value = st.tierLabel
  if (st.fps !== undefined) remoteFps.value = st.fps
  if (st.rtt !== undefined) remoteRtt.value = st.rtt
  if (st.monitors) remoteMonitors.value = st.monitors
  if (st.selectedMonitor !== undefined) remoteSelectedMonitor.value = st.selectedMonitor
  if (st.clipboardEnabled !== undefined) remoteClipboard.value = st.clipboardEnabled
  if (st.audioEnabled !== undefined) remoteAudio.value = st.audioEnabled
  if (st.recording !== undefined) remoteRecording.value = st.recording
  if (st.recordingStatusText !== undefined) remoteRecordingText.value = st.recordingStatusText
  if (st.recordingModeLabel !== undefined) remoteRecordingMode.value = st.recordingModeLabel
  if (st.scrollSpeed !== undefined) remoteScrollSpeed.value = st.scrollSpeed
  if (st.kbActive !== undefined) remoteKbActive.value = st.kbActive
  if (st.isTouch !== undefined) remoteIsTouch.value = st.isTouch
  if (st.connected) {
    controlRetryState.value = null
    if (webrtcFallback.value) {
      webrtcFallback.value = false
      emit('webrtc-fallback', false)
    }
    if (!wasConnected) {
      emit('webrtc-connected')
    }
  }
}

function onRemoteWebrtcFailed(reason?: string) {
  const failedMode = desiredControlMode.value !== 'view_only'
    ? desiredControlMode.value
    : remoteControlMode.value
  remoteConnected.value = false
  remoteAudio.value = false
  remoteControlMode.value = 'view_only'
  desiredControlMode.value = 'view_only'

  // 一体化实时流失败：始终无缝切回旧版高清低频看屏，保持画面可用与控制按钮保留
  if (!webrtcFallback.value) {
    webrtcFallback.value = true
    emit('webrtc-fallback', true)
  }

  // 初始「仅观看」失败：静默退回旧版看屏，不弹错误提示；
  // 只有用户主动切换为协同/独占控制时失败，才提示可再次重试。
  if (failedMode === 'shared' || failedMode === 'teacher_only') {
    const label = failedMode === 'teacher_only' ? '独占控制' : '协同控制'
    const detail = reason ? `（${reason}）` : ''
    controlRetryState.value = {
      mode: failedMode,
      message: `${label}连接失败${detail}，已切回高清看屏，可点击重试`,
    }
    ElMessage.warning(`${label}连接失败，可点击重试`)
  } else {
    controlRetryState.value = null
  }
}

async function switchControlMode(mode: ControlMode) {
  if (!props.device?.online || !canRemoteDesktop.value) return
  controlRetryState.value = null
  desiredControlMode.value = mode
  remoteControlMode.value = mode
  if (mode === 'view_only') {
    if (!webrtcFallback.value && rdRef.value) {
      await rdRef.value.applyControlMode('view_only')
    }
    return
  }
  if (webrtcFallback.value) {
    webrtcFallback.value = false
    emit('webrtc-fallback', false)
    await nextTick()
    if (rdRef.value && !rdRef.value.isConnected && !rdRef.value.isConnecting) {
      rdRef.value.connect()
    }
    return
  }
  if (rdRef.value) {
    if (!rdRef.value.isConnected && !rdRef.value.isConnecting) {
      rdRef.value.connect()
    }
    await rdRef.value.applyControlMode(mode)
  }
}

function retryControlConnect() {
  if (!controlRetryState.value) return
  void switchControlMode(controlRetryState.value.mode)
}

function onDockKeyboard() {
  rdRef.value?.toggleKeyboard?.()
}

function onDockCombo(cmd: string) {
  rdRef.value?.onComboCommand?.(cmd)
}
function onDockTier(cmd: 'smooth' | 'balanced' | 'hd' | 'ultra' | 'custom') {
  rdRef.value?.onTierCommand?.(cmd)
}
function onDockMonitorChange(idx: number) {
  rdRef.value?.onMonitorChange?.(idx)
}
function onDockClipboard(val: boolean) {
  rdRef.value?.setClipboardEnabled?.(val)
}
function onDockAudio(val: boolean) {
  rdRef.value?.setAudioEnabled?.(val)
}
function onDockRecording() {
  rdRef.value?.toggleRecording?.()
}
function onDockScrollSpeed(val: number) {
  rdRef.value?.setScrollSpeed?.(val)
}
function onDockSwitchProtocol(tab: 'webrtc' | 'vnc') {
  if (webrtcFallback.value) {
    webrtcFallback.value = false
    emit('webrtc-fallback', false)
    nextTick(() => rdRef.value?.switchProtocol?.(tab))
    return
  }
  rdRef.value?.switchProtocol?.(tab)
}
function onDockFileTransfer() {
  if (rdRef.value?.openFileTransfer) {
    rdRef.value.openFileTransfer()
  } else if (props.device?.id) {
    window.open(`/files?device=${encodeURIComponent(props.device.id)}`, '_blank')
  }
}

function toggleRemoteFullscreen() {
  rdRef.value?.toggleFullscreen()
}

function retryLivePreview() {
  if (!props.device?.online || !canRemoteDesktop.value) return
  controlRetryState.value = null
  desiredControlMode.value = 'view_only'
  webrtcFallback.value = false
  emit('webrtc-fallback', false)
}

// 各操作的在途状态（key 见模板），用于按钮 loading / 开关 loading
const pending = reactive(new Set<string>())

const volumeValue = ref(50)
const keysInput = ref('')

// 「引导上网」下发目标：当前单设备
const webTargets = () => (props.device ? [props.device.id] : [])

// 操作轨道折叠状态（默认收起，避免占据画面/进程空间）；记忆用户偏好
const RAIL_KEY = 'dcp_rail_open'
const railOpen = ref<string[]>(localStorage.getItem(RAIL_KEY) === '1' ? ['ctl'] : [])
watch(railOpen, (v) => {
  localStorage.setItem(RAIL_KEY, v.includes('ctl') ? '1' : '0')
})

// 内层折叠（常用组 core / 引导上网 web）独立记忆；默认仅展开常用组，占位可控又不丢常用
const SUB_KEY = 'dcp_rail_sub_open'
function loadSubOpen(): string[] {
  try {
    const raw = localStorage.getItem(SUB_KEY)
    if (raw) {
      const arr = JSON.parse(raw)
      if (Array.isArray(arr)) return arr.filter((x): x is string => typeof x === 'string')
    }
  } catch {
    // ignore — 用默认
  }
  return ['core']
}
const subOpen = ref<string[]>(loadSubOpen())
watch(subOpen, (v) => {
  localStorage.setItem(SUB_KEY, JSON.stringify(v))
}, { deep: true })

const hasProcess = computed(() => licenseStore.hasFeature('classroom.process'))
const hasNetguard = computed(() => licenseStore.hasFeature('netguard'))
// 无人登录(登录屏)：设备在线但跑 headless 客户端（仅看屏/远程控制核心模块，
// classroom/netguard 等完整模块未加载）。指挥台据此显示登录屏状态、
// 不自动发射完整模块查询（否则被客户端拒为「Unknown module」）。
const isLoginScreen = computed(() => !!props.device?.online && !!props.device?.headless)
const hasLock = computed(() => licenseStore.hasFeature('classroom.lock'))
const hasSysctl = computed(() => licenseStore.hasFeature('sysctl'))
const hasCoreCtl = computed(() => hasLock.value || hasSysctl.value)

const displayName = computed(() => (props.device ? deviceDisplayName(props.device) : ''))
const friendlyName = computed(() => (props.device ? deviceFriendlyName(props.device) : ''))
// 标题已显示学生名时，副行只显示设备身份(计算机名(设备id))，避免学生名重复
const deviceIdent = computed(() => (props.device ? deviceNameWithId(props.device) : ''))
const avatarText = computed(() => {
  const s = friendlyName.value || '?'
  return s.trim().charAt(0).toUpperCase() || '?'
})

// 实时画面只显示推流帧；高清截图改为弹窗展示，不再覆盖实时画面（避免"卡住"观感）
const currentImage = computed(() => {
  const id = props.device?.id
  if (!id) return ''
  return screenwatchStore.frames[id]?.image_data_url || ''
})

const foregroundFull = computed(() => {
  const d = props.device
  if (!d) return ''
  return [d.foreground_app, d.foreground_title].filter(Boolean).join(' — ')
})
const foregroundRel = computed(() => relTime(props.device?.foreground_at))

function relTime(ts?: string | null): string {
  if (!ts) return ''
  const t = new Date(ts).getTime()
  if (Number.isNaN(t)) return ''
  const sec = Math.max(0, Math.floor((Date.now() - t) / 1000))
  if (sec < 60) return `${sec}秒前`
  if (sec < 3600) return `${Math.floor(sec / 60)}分钟前`
  if (sec < 86400) return `${Math.floor(sec / 3600)}小时前`
  return `${Math.floor(sec / 86400)}天前`
}

// 统一执行：置 loading、成功/失败提示、异常上抛供调用方回滚乐观状态
async function run(key: string, fn: () => Promise<unknown>, okMsg: string): Promise<void> {
  if (!props.device || pending.has(key)) return
  pending.add(key)
  try {
    await fn()
    if (okMsg) ElMessage.success(okMsg)
  } catch (e: any) {
    ElMessage.error(e?.message || '操作失败')
    throw e
  } finally {
    pending.delete(key)
  }
}

const hiresGuard = createLatestRequest()
const monitorsGuard = createLatestRequest()
const recentUrlGuard = createLatestRequest()

// 捕获截图：优先向设备拉取一帧高清图；若设备暂未响应且当前已有 WebRTC 实时视频帧，
// 自动截取当前高清视频画面作为兜底，确保截屏功能可用。
async function captureScreenshot() {
  const deviceId = props.device?.id
  if (!deviceId) return
  const token = hiresGuard.next()
  hiresLoading.value = true
  try {
    const fetched = await screenwatchStore.fetchHires(deviceId)
    if (!hiresGuard.isCurrent(token)) return
    let frame: ScreenwatchFrame | null =
      fetched ||
      (screenwatchStore.hiresFrame && screenwatchStore.hiresFrame.device_id === deviceId
        ? screenwatchStore.hiresFrame
        : null)
    if (!frame) {
      const vidFrame = rdRef.value?.captureVideoFrame?.()
      if (vidFrame) {
        frame = {
          device_id: deviceId,
          image_data_url: vidFrame.image_data_url,
          width: vidFrame.width,
          height: vidFrame.height,
          captured_at: vidFrame.captured_at,
          monitor_index: remoteSelectedMonitor.value,
          frame_hash: '',
        }
      }
    }
    if (frame) {
      hiresFrame.value = { ...frame }
      hiresDialog.value = true
    } else {
      ElMessage.warning('未获取到截图，请稍后重试')
    }
  } catch {
    if (!hiresGuard.isCurrent(token)) return
    ElMessage.error('截图失败')
  } finally {
    if (hiresGuard.isCurrent(token)) {
      hiresLoading.value = false
    }
  }
}

// 下载当前高清截图（data URL → <a download>）
function downloadHires() {
  const f = hiresFrame.value
  if (!f?.image_data_url) return
  const mimeExt = (/^data:image\/(\w+)/.exec(f.image_data_url)?.[1]) || 'png'
  const ext = mimeExt === 'jpeg' ? 'jpg' : mimeExt
  const name = (props.device ? deviceDisplayName(props.device) : 'device').replace(/[\\/:*?"<>|\s]/g, '_')
  const ts = String(f.captured_at || '').replace(/[\\/:*?"<>|.\s]/g, '-')
  const a = document.createElement('a')
  a.href = f.image_data_url
  a.download = `screenshot_${name}_${ts || 'now'}.${ext}`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

async function listMonitors() {
  const deviceId = props.device?.id
  if (!deviceId) return
  const token = monitorsGuard.next()
  try {
    const res = await screenwatchStore.fetchMonitors(deviceId)
    if (!monitorsGuard.isCurrent(token)) return
    monitors.value = res
  } catch {
    if (!monitorsGuard.isCurrent(token)) return
    monitors.value = []
  }
}

// 锁定类：以 device.* 当前态驱动开关，乐观更新后由 WS device_state_changed 回填
async function toggleLock(kind: 'screen' | 'input' | 'desktop' | 'hotkey', on: boolean) {
  const d = props.device
  if (!d) return
  const ids = [d.id]
  const map = {
    screen: { field: 'lock_screen' as const, on: () => lockScreens(ids), off: () => unlockScreens(ids) },
    input: { field: 'input_lock' as const, on: () => lockInput(ids), off: () => unlockInput(ids) },
    desktop: { field: 'desktop_lock' as const, on: () => lockDesktop(ids), off: () => unlockDesktop(ids) },
    hotkey: { field: 'hotkey_block' as const, on: () => blockHotkeys(ids), off: () => unblockHotkeys(ids) },
  }[kind]
  const prev = d[map.field]
  d[map.field] = on // 乐观
  try {
    await run(`lock_${kind}`, () => (on ? map.on() : map.off()), on ? '已开启' : '已解除')
  } catch {
    d[map.field] = prev // 失败回滚
  }
}

async function power(kind: 'shutdown' | 'restart' | 'logout' | 'sleep' | 'cancel') {
  const d = props.device
  if (!d) return
  const ids = [d.id]
  if (kind === 'shutdown' || kind === 'restart') {
    const label = kind === 'shutdown' ? '关机' : '重启'
    try {
      await ElMessageBox.confirm(`确认对「${displayName.value}」执行${label}？`, label, { type: 'warning' })
    } catch {
      return
    }
  }
  const m = {
    shutdown: { fn: () => shutdownDevices(ids), msg: '已下发关机' },
    restart: { fn: () => restartDevices(ids), msg: '已下发重启' },
    logout: { fn: () => logoutDevices(ids), msg: '已下发注销' },
    sleep: { fn: () => sleepDevices(ids), msg: '已下发睡眠' },
    cancel: { fn: () => cancelShutdown(ids), msg: '已取消关机/重启' },
  }[kind]
  await run(`power_${kind}`, m.fn, m.msg).catch(() => {})
}

async function volume(kind: 'mute' | 'unmute' | 'set') {
  const d = props.device
  if (!d) return
  const ids = [d.id]
  if (kind === 'set') {
    await run('vol_set', () => sendVolumeCommand(ids, 'set', volumeValue.value), `音量已设为 ${volumeValue.value}%`).catch(() => {})
  } else {
    await run(`vol_${kind}`, () => sendVolumeCommand(ids, kind), kind === 'mute' ? '已静音' : '已取消静音').catch(() => {})
  }
}

async function loadRecentUrl(deviceId: string) {
  if (!deviceId || !props.device?.online || !hasNetguard.value || isLoginScreen.value) {
    recentUrlGuard.invalidate()
    recentUrl.value = ''
    recentLoading.value = false
    return
  }
  const token = recentUrlGuard.next()
  recentLoading.value = true
  recentUrl.value = ''
  try {
    const resp: any = await getDeviceAuditLog(deviceId, { kind: 'http', limit: 5 })
    if (!recentUrlGuard.isCurrent(token)) return
    const rows: any[] = Array.isArray(resp?.result?.logs) ? resp.result.logs : []
    const hit = rows.find(r => r && (r.url || r.domain))
    recentUrl.value = hit ? (hit.url || hit.domain || '') : ''
  } catch {
    if (!recentUrlGuard.isCurrent(token)) return
    recentUrl.value = ''
  } finally {
    if (recentUrlGuard.isCurrent(token)) {
      recentLoading.value = false
    }
  }
}

// 发送按键：走客户端原生输入注入（_input_injector / SendInput），无 PowerShell 进程开销，
// 不与屏幕推流争 CPU。combo=组合键，text=键入文本。
async function sendKeyCombo(combo: string[], label: string) {
  const d = props.device
  if (!d) return
  await run('send_keys', () => sysctlSendKeys([d.id], { combo }), `已发送：${label}`).catch(() => {})
}
function sendText() {
  const d = props.device
  const t = keysInput.value
  if (!d || !t) return
  run('send_keys', () => sysctlSendKeys([d.id], { text: t }), '已键入文本')
    .then(() => { keysInput.value = '' })
    .catch(() => {})
}

// 切换设备：重置按需数据并拉取最近网址 / 系统限制状态
watch(
  () => props.device?.id,
  (id) => {
    hiresGuard.invalidate()
    hiresLoading.value = false
    monitorsGuard.invalidate()
    hiresFrame.value = null
    hiresDialog.value = false
    monitors.value = []
    recentUrl.value = ''
    keysInput.value = ''
    remoteControlMode.value = 'view_only'
    desiredControlMode.value = 'view_only'
    controlRetryState.value = null
    mobileMoreOpen.value = false
    webrtcFallback.value = false
    remoteConnected.value = false
    remoteFps.value = null
    remoteRtt.value = null
    remoteMonitors.value = []
    remoteAudio.value = false
    remoteRecording.value = false
    remoteRecordingText.value = ''
    remoteRecordingMode.value = ''
    remoteKbActive.value = false
    if (id) {
      loadRecentUrl(id)
    } else {
      recentUrlGuard.invalidate()
      recentLoading.value = false
    }
  },
  { immediate: true },
)

watch(
  () => props.device?.online,
  (online, prevOnline) => {
    if (online && prevOnline === false && canRemoteDesktop.value) {
      controlRetryState.value = null
      desiredControlMode.value = 'view_only'
      webrtcFallback.value = false
      emit('webrtc-fallback', false)
    } else if (!online) {
      remoteControlMode.value = 'view_only'
      desiredControlMode.value = 'view_only'
      controlRetryState.value = null
      mobileMoreOpen.value = false
      remoteConnected.value = false
      remoteAudio.value = false
      remoteFps.value = null
      remoteRtt.value = null
    }
  },
)

// 登录屏 headless → 用户态切回：isLoginScreen 翻 false 时，重新拉取此前被跳过的
// 系统限制 / 最近网址（进程面板因 v-else 重新挂载会自动加载，无需在此触发）。
watch(isLoginScreen, (now, was) => {
  const id = props.device?.id
  if (was && !now && id) {
    loadRecentUrl(id)
  }
})
</script>

<style scoped>
.dcp {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: 100%;
  min-width: 0;
  overflow-y: auto;
  overflow-x: hidden;
}

/* ===== 顶部融入式 header（无卡片，仅底部分隔线） ===== */
.dcp-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--el-border-color-light);
  flex: 0 0 auto;
}
.dcp-head-main { display: flex; align-items: center; gap: 12px; }
.dcp-avatar {
  flex: 0 0 auto;
  width: 44px;
  height: 44px;
  border-radius: 11px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 19px;
  font-weight: 700;
  color: #fff;
  background: linear-gradient(135deg, #5865f2, #4752c4);
}
.dcp-id-text { flex: 1 1 auto; min-width: 0; }
.dcp-name-row { display: flex; align-items: center; gap: 8px; min-width: 0; }
.dcp-name {
  font-size: 17px;
  font-weight: 600;
  color: var(--el-text-color-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 60%;
}
.dcp-battery {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-color-success);
}
.dcp-battery.low { color: var(--el-color-danger); }
.dcp-sub {
  margin-top: 3px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.dcp-sub .dot { margin: 0 5px; opacity: 0.5; }
.dcp-sub .os { color: var(--el-text-color-placeholder); }
.dcp-close { flex: 0 0 auto; align-self: flex-start; }

.dcp-activity { display: flex; flex-direction: column; gap: 6px; }
.act-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  min-width: 0;
  color: var(--el-text-color-regular);
}
.act-ic { flex: 0 0 auto; color: var(--el-text-color-secondary); }
.act-app { font-weight: 600; color: var(--el-text-color-primary); flex: 0 0 auto; }
.act-detail,
.act-url {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--el-text-color-secondary);
}
.act-url { color: var(--el-color-primary); }
.act-empty { color: var(--el-text-color-placeholder); font-style: italic; }
.act-time { flex: 0 0 auto; margin-left: auto; font-size: 11px; color: var(--el-text-color-placeholder); }

.dcp-badges { display: flex; flex-wrap: wrap; gap: 6px; }
.dcp-badges .clickable { cursor: pointer; }

/* ===== 一体化屏幕舞台 + 零跳动底坞（跟随浅/暗主题） ===== */
.dcp-screen-deck {
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-lg);
  border: 1px solid var(--line);
  background: var(--surface-2);
  overflow: hidden;
  flex: 0 0 auto;
  box-shadow: var(--e1);
  transition: border-color 0.18s var(--ease), box-shadow 0.18s var(--ease);
}
.dcp-screen-deck[data-mode="shared"] {
  border-color: color-mix(in srgb, var(--good) 58%, var(--line));
}
.dcp-screen-deck[data-mode="teacher_only"] {
  border-color: color-mix(in srgb, var(--bad) 62%, var(--line));
}
.dcp-screen {
  position: relative;
  background: var(--surface-2);
  width: 100%;
  aspect-ratio: 16 / 9;
  max-height: 58vh;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
}
.dcp-screen > :deep(.remote-desktop-page) { width: 100%; height: 100%; }
.dcp-screen-img { width: 100%; height: 100%; object-fit: contain; }
.dcp-screen-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  color: var(--ink-400);
  font-size: 13px;
}
.dcp-dock {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 10px;
  background: var(--surface);
  border-top: 1px solid var(--line);
  flex: 0 0 auto;
}
.dcp-mode-seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  border: 1px solid var(--line);
  flex-shrink: 0;
}
.dcp-mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 9px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--ink-500);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.16s var(--ease), color 0.16s var(--ease);
}
.dcp-mode-btn:hover:not(:disabled) {
  color: var(--ink-900);
  background: var(--line-soft);
}
.dcp-mode-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.dcp-mode-btn.active[data-mode="view_only"] {
  background: var(--surface);
  color: var(--ink-900);
  box-shadow: var(--e1);
}
.dcp-mode-btn.active[data-mode="shared"] {
  background: var(--good);
  color: #fff;
}
.dcp-mode-btn.active[data-mode="teacher_only"] {
  background: var(--bad);
  color: #fff;
}
.dcp-dock-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-left: auto;
}
.dcp-dock-tools :deep(.el-button + .el-button) {
  margin-left: 0;
}
.dcp-telemetry {
  font-size: 11px;
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  padding: 0 4px;
}
.dcp-rec-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--bad) 45%, transparent);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s ease;
}
.dcp-rec-pill:hover {
  background: color-mix(in srgb, var(--bad) 22%, transparent);
}
.dcp-rec-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--bad);
  flex-shrink: 0;
  animation: dcp-rec-pulse 1.2s ease-in-out infinite;
}
@keyframes dcp-rec-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}
.dock-btn-txt { margin-left: 4px; }
.dcp-more-pop {
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 12.5px;
  color: var(--ink-700);
}
.dcp-more-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.dcp-more-slider { gap: 12px; }
.dcp-more-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--line-soft);
}
.dcp-retry-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  background: var(--warn-soft);
  border-top: 1px solid color-mix(in srgb, var(--warn) 40%, var(--line));
  color: var(--ink-900);
  font-size: 12.5px;
}
.dcp-retry-msg {
  flex: 1 1 200px;
  line-height: 1.4;
}
.dcp-retry-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.dcp-more-tray {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px;
  background: var(--surface-2);
  border-top: 1px solid var(--line);
  font-size: 13px;
  color: var(--ink-700);
}
.dcp-more-tray-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-600);
}
.dcp-monitors { flex: 0 0 auto; max-width: 360px; }

/* ===== 操作轨道（折叠容器 + 横向 grid 分组） ===== */
.dcp-rail-collapse {
  flex: 0 0 auto;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  overflow: hidden;
}
.dcp-rail-collapse :deep(.el-collapse-item__header) { padding: 0 12px; border-bottom: none; }
.dcp-rail-collapse :deep(.el-collapse-item__wrap) { border-bottom: none; }
.dcp-rail-collapse :deep(.el-collapse-item__content) { padding: 4px 12px 12px; }
.rail-collapse-ic { margin-right: 6px; color: var(--el-text-color-secondary); }
.rail-collapse-title { font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); }
.rail-collapse-sub { margin-left: 10px; font-size: 12px; color: var(--el-text-color-placeholder); }
/* 操作轨道：去卡片化，各功能用一条细横线分隔，标题左、内容右，更省纵向空间 */
.dcp-rail { display: flex; flex-direction: column; }

/* 内层折叠（常用组 / 引导上网）：去边框、紧凑表头，与外层折叠风格区分（更轻） */
.dcp-sub-collapse { border: none; }
.dcp-sub-collapse :deep(.el-collapse-item__header) {
  height: auto;
  padding: 8px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-size: 13px;
}
.dcp-sub-collapse :deep(.el-collapse-item:first-child .el-collapse-item__header) { padding-top: 2px; }
.dcp-sub-collapse :deep(.el-collapse-item__wrap) { border-bottom: none; }
.dcp-sub-collapse :deep(.el-collapse-item__content) { padding: 4px 0 8px; }
.sub-collapse-title { font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); }
.dcp-rail-inner { display: flex; flex-direction: column; }
.rail-sec {
  display: flex;
  gap: 14px;
  padding: 10px 0;
  border-top: 1px solid var(--el-border-color-lighter);
}
.rail-sec:first-child { border-top: none; padding-top: 2px; }
.rail-sec-title {
  flex: 0 0 56px;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
  padding-top: 5px;
}
.rail-sec-body {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
/* 富组件（引导上网）整块占满：标题在上、内容在下 */
.rail-sec--block { flex-direction: column; gap: 8px; }
.rail-sec--block .rail-sec-title { flex: none; padding-top: 0; }

/* 无人登录(登录屏)占位：完整模块未加载，提示暂不可用 */
.rail-unavailable {
  padding: 10px 12px;
  font-size: 13px;
  color: var(--el-text-color-placeholder);
  font-style: italic;
}

.rail-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}
.rail-title-actions { display: inline-flex; align-items: center; gap: 6px; }
.rail-toggles { display: flex; flex-wrap: wrap; gap: 8px 18px; }
.rail-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.rail-btns { display: flex; flex-wrap: wrap; gap: 8px; }
.rail-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }

/* ===== 进程管理 ===== */
.dcp-proc { display: flex; flex-direction: column; gap: 8px; flex: 0 0 auto; }

/* ===== 高清截图弹窗 ===== */
.hires-body { max-height: 72vh; overflow: auto; text-align: center; }
.hires-img { max-width: 100%; height: auto; border-radius: 6px; }
.hires-footer { display: flex; align-items: center; gap: 8px; }
.hires-footer .grow { flex: 1 1 auto; }
.hires-meta { font-size: 12px; color: var(--el-text-color-secondary); }

/* ===== 移动端 ===== */
@media (max-width: 900px) {
  .dcp-screen { max-height: 44vh; }
  .dcp-dock {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    padding: 8px;
  }
  .dcp-mode-seg {
    width: 100%;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .dcp-mode-btn {
    height: 36px;
    justify-content: center;
    padding: 0 6px;
    font-size: 12.5px;
  }
  .dcp-dock-tools {
    width: 100%;
    margin-left: 0;
    gap: 6px;
  }
  .dcp-telemetry {
    display: none;
  }
  .dcp-retry-bar {
    flex-direction: column;
    align-items: stretch;
  }
  .dcp-retry-actions {
    justify-content: flex-end;
  }
  .rail-sec { flex-direction: column; gap: 6px; }
  .rail-sec-title { flex: none; padding-top: 0; }
  .dcp-name { max-width: 50%; }
}
</style>
