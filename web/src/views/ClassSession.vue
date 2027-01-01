<template>
  <div class="class-session-page">
    <!-- 未开课 -->
    <UiCard v-if="!activeSession">
      <template #header>
        <div class="card-hd">
          <span>课堂签到</span>
          <UiButton variant="primary" @click="openStartDialog">开始上课</UiButton>
        </div>
      </template>
      <el-empty description="当前没有进行中的课堂">
        <template #image><el-icon :size="64" :color="'var(--ink-400)'"><School /></el-icon></template>
      </el-empty>
    </UiCard>

    <!-- 上课中 -->
    <template v-if="activeSession">
      <UiCard class="session-info-card">
        <template #header>
          <div class="card-hd">
            <div class="session-title-area">
              <el-tag type="success" effect="dark" size="large">上课中</el-tag>
              <span class="session-title">{{ activeSession.title || '课堂签到' }}</span>
              <el-tag v-if="activeSession.class_name" type="info">{{ activeSession.class_name }}</el-tag>
              <el-tag size="small" effect="plain">{{ checkinModeLabel(activeCheckinMode) }}</el-tag>
              <el-tag v-if="(activeSession.late_after_min || 0) > 0" size="small" type="warning" effect="plain">
                迟到 &gt;{{ activeSession.late_after_min }}分钟
              </el-tag>
              <el-tag v-if="isForceActive" size="small" type="danger" effect="plain">强制全屏</el-tag>
            </div>
            <div class="session-actions">
              <UiButton v-if="hasAnySecret" @click="openSecretDialog()">展示暗号</UiButton>
              <UiButton
                v-if="checkoutStatus !== 'open'"
                variant="primary"
                @click="openCheckoutDialog"
              >
                {{ checkoutStatus === 'closed' ? '重新签退' : '发起签退' }}
              </UiButton>
              <el-popconfirm
                v-if="isForceActive"
                title="确定取消全课堂后续的强制全屏签到/签退？所有设备将立即退出全屏置顶。"
                confirm-button-text="确定解除"
                cancel-button-text="取消"
                @confirm="handleCancelForceAll"
              >
                <template #reference>
                  <el-button type="warning" plain :loading="cancellingForce">解除全员强制</el-button>
                </template>
              </el-popconfirm>
              <UiButton @click="handleResend" :loading="resending">重发签到</UiButton>
              <UiButton @click="handleEdit">编辑</UiButton>
              <UiButton @click="handleExport">
                <template #icon><UiIcon name="download" :size="14" /></template>
                导出
              </UiButton>
              <el-popconfirm
                :title="closeConfirmText"
                @confirm="handleClose"
                confirm-button-text="确定下课"
                cancel-button-text="取消"
              >
                <template #reference>
                  <el-button type="danger" :loading="closing">下课</el-button>
                </template>
              </el-popconfirm>
            </div>
          </div>
        </template>

        <div class="session-meta">
          <span>上课时间：{{ activeSession.started_at || activeSession.created_at }}</span>
          <span v-if="activeSession.expires_at">下课时间：{{ activeSession.expires_at }}</span>
          <span v-if="isForceActive && activeSession.force_emergency_code" class="emergency-chip">
            应急退出口令：
            <code>{{ showEmergencyCode ? activeSession.force_emergency_code : '••••' }}</code>
            <el-button link type="primary" size="small" @click="showEmergencyCode = !showEmergencyCode">
              {{ showEmergencyCode ? '隐藏' : '查看' }}
            </el-button>
          </span>
        </div>

        <!-- 签退状态条：清晰呈现签退进度与快捷操作，平时不占空间 -->
        <div
          v-if="checkoutStatus === 'open' || checkoutStatus === 'closed' || activeSession.checkout_enabled"
          class="checkout-strip"
          :class="`state-${checkoutStatus}`"
        >
          <div class="checkout-strip-info">
            <template v-if="checkoutStatus === 'open'">
              <span class="strip-dot active" />
              <strong>签退进行中</strong>
              <span class="strip-stat">
                已签退 <b>{{ stats.checkout_done_count || 0 }}</b> / {{ stats.bound_count || 0 }}
              </span>
              <el-tag size="small" effect="plain">{{ checkoutModeLabel(activeSession.checkout_mode) }}</el-tag>
            </template>
            <template v-else-if="checkoutStatus === 'closed'">
              <span class="strip-dot" />
              <span>签退已结束 · 已签退 <b>{{ stats.checkout_done_count || 0 }}</b> / {{ stats.bound_count || 0 }}</span>
            </template>
            <template v-else>
              <span class="strip-dot" />
              <span v-if="activeSession.checkout_trigger === 'auto'">
                将在下课前 <b>{{ activeSession.checkout_before_end_min || 5 }}</b> 分钟自动发起签退（{{ checkoutModeLabel(activeSession.checkout_mode) }}）
              </span>
              <span v-else>
                已开启签退（{{ checkoutModeLabel(activeSession.checkout_mode) }}），可随时手动发起
              </span>
            </template>
          </div>
          <div class="checkout-strip-actions">
            <template v-if="checkoutStatus === 'open'">
              <el-button
                v-if="activeSession.checkout_mode === 'passcode' || activeSession.checkout_mode === 'gesture'"
                size="small"
                @click="openSecretDialog('checkout')"
              >展示签退暗号</el-button>
              <el-button size="small" :loading="resendingCheckout" @click="handleResendCheckout()">重发签退</el-button>
              <el-popconfirm title="结束签退窗口（不下课）？" @confirm="handleCloseCheckout">
                <template #reference>
                  <el-button size="small" type="warning" plain :loading="closingCheckout">结束签退</el-button>
                </template>
              </el-popconfirm>
            </template>
            <el-button v-else size="small" type="primary" plain @click="openCheckoutDialog">
              {{ checkoutStatus === 'closed' ? '重新开启签退' : '立即发起签退' }}
            </el-button>
          </div>
        </div>
      </UiCard>

      <!-- 座位板：实时点名 / 标记 / 解绑（点击座位弹出操作菜单） -->
      <LiveSeatBoard
        :seats="boardSeats"
        :stats="boardStats"
        style="margin-top: 16px"
        @command="onBoardCommand"
        @batch="onBatch"
      />

      <!-- 临时签到 / 审计日志 -->
      <UiCard v-if="extras.length > 0 || auditEvents.length > 0" style="margin-top: 16px">
        <el-tabs v-model="infoTab">
          <el-tab-pane v-if="extras.length > 0" :label="`临时签到 (${extras.length})`" name="extras">
            <el-alert type="info" :closable="false" style="margin-bottom: 8px">
              <span>这是历史未入名册的签到审计记录；新发生的签到会自动以“临时”标记加入课堂名册。</span>
            </el-alert>
            <div v-if="isMobile" class="mobile-detail-list">
              <MobileListCard
                v-for="row in extras"
                :key="`${row.student_id}-${row.device_id}`"
                class="stack-actions-card"
              >
                <template #title>{{ row.student_name || row.student_id }}</template>
                <template #status>
                  <el-tag v-if="row.student_class" size="small" type="info">{{ row.student_class }}</el-tag>
                </template>
                <template #meta>
                  <span>学号: {{ row.student_id }}</span>
                  <span>设备: {{ deviceIdentById(row.device_id) }}</span>
                  <span v-if="row.bound_at">{{ row.bound_at }}</span>
                </template>
                <template #actions>
                  <el-popconfirm title="确定解绑该学生？" @confirm="handleUnbind(row.student_id, row.student_name)">
                    <template #reference>
                      <el-button type="danger" size="small" plain>解绑</el-button>
                    </template>
                  </el-popconfirm>
                </template>
              </MobileListCard>
            </div>
            <el-table v-else :data="extras" stripe size="small" empty-text="无">
              <el-table-column prop="student_name" label="姓名" min-width="100" />
              <el-table-column prop="student_id" label="学号" min-width="120" />
              <el-table-column prop="student_class" label="原班级" min-width="100" />
              <el-table-column prop="device_id" label="设备" min-width="120">
                <template #default="{ row }">
                  <span>{{ deviceIdentById(row.device_id) }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="bound_at" label="签到时间" min-width="160" />
              <el-table-column label="操作" width="100" fixed="right">
                <template #default="{ row }">
                  <el-popconfirm title="确定解绑该学生？" @confirm="handleUnbind(row.student_id, row.student_name)">
                    <template #reference>
                      <el-button type="danger" size="small" text>解绑</el-button>
                    </template>
                  </el-popconfirm>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`审计日志 (${auditEvents.length})`" name="audit">
            <div v-if="isMobile" class="mobile-detail-list">
              <MobileListCard
                v-for="(row, idx) in auditEvents"
                :key="row.id ?? idx"
              >
                <template #title>
                  <el-tag size="small" :type="eventTypeMap[row.event_type]?.type || 'info'">
                    {{ eventTypeMap[row.event_type]?.label || row.event_type }}
                  </el-tag>
                </template>
                <template #meta>
                  <span>{{ row.created_at }}</span>
                  <span>操作人: {{ row.actor_id || row.actor_type }}</span>
                </template>
                <template #extra>
                  <span class="muted audit-detail-text">{{ formatDetail(row.detail_json) }}</span>
                </template>
              </MobileListCard>
              <el-empty v-if="auditEvents.length === 0" description="暂无审计记录" :image-size="60" />
            </div>
            <el-table v-else :data="auditEvents" stripe size="small" empty-text="暂无审计记录">
              <el-table-column prop="created_at" label="时间" width="180" />
              <el-table-column prop="event_type" label="事件" width="120">
                <template #default="{ row }">
                  <el-tag size="small" :type="eventTypeMap[row.event_type]?.type || 'info'">
                    {{ eventTypeMap[row.event_type]?.label || row.event_type }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="actor_type" label="操作人" width="100">
                <template #default="{ row }">
                  {{ row.actor_id || row.actor_type }}
                </template>
              </el-table-column>
              <el-table-column prop="detail_json" label="详情" min-width="200">
                <template #default="{ row }">
                  <span class="muted">{{ formatDetail(row.detail_json) }}</span>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </UiCard>
    </template>

    <!-- 开课对话框（清晰分段 + 移动端自适应 + 自动缓存偏好） -->
    <el-dialog v-model="showStartDialog" title="开始上课" width="min(560px, 94vw)" class="start-session-dialog">
      <div class="dialog-scroll-body">
        <el-form :model="startForm" :label-width="isMobile ? undefined : '82px'" :label-position="isMobile ? 'top' : 'right'">
          <div class="form-group-card">
            <div class="group-title">基础信息</div>
            <el-form-item label="课堂名称">
              <el-input v-model="startForm.title" placeholder="如: 第3节 信息技术" maxlength="100" />
            </el-form-item>
            <el-form-item label="班级">
              <el-select
                v-model="startForm.class_names"
                multiple
                filterable
                allow-create
                default-first-option
                clearable
                placeholder="选择班级（可多选并班）"
                style="width: 100%"
                @change="onClassNamesChange"
                @visible-change="(v: boolean) => v && refreshClasses()"
              >
                <el-option v-for="c in classList" :key="c" :label="c" :value="c" />
              </el-select>
              <div v-if="rosterPreviewLoading" class="muted sub-hint">正在加载班级名册...</div>
              <div v-else-if="rosterPreviewCount > 0" class="muted sub-hint">
                {{ startForm.class_names.length > 1 ? '并班（去重后）' : '该班级' }}共 <b>{{ rosterPreviewCount }}</b> 名学生
              </div>
              <div v-else-if="startForm.class_names.length && rosterPreviewFetched" class="muted sub-hint">
                当前班级暂无学生成员（仅按设备范围签到）
              </div>
            </el-form-item>
            <el-form-item label="课时长度">
              <el-select
                v-model="startForm.expires_in_min"
                filterable
                allow-create
                default-first-option
                placeholder="选择或输入分钟数"
                @change="onDurationChange"
                style="width: 100%"
              >
                <el-option :value="30" label="30 分钟" />
                <el-option :value="45" label="45 分钟" />
                <el-option :value="60" label="60 分钟" />
                <el-option :value="80" label="80 分钟" />
                <el-option :value="90" label="90 分钟" />
                <el-option :value="120" label="120 分钟" />
              </el-select>
            </el-form-item>
            <el-form-item label="设备范围" style="margin-bottom: 0">
              <el-select
                v-model="startForm.device_ids"
                multiple
                filterable
                collapse-tags
                collapse-tags-tooltip
                :max-collapse-tags="2"
                placeholder="留空 = 下发给全部设备"
                style="width: 100%"
              >
                <DeviceOptions :devices="devicesStore.sortedDevices">
                  <template #default="{ device }">
                    <el-option :label="deviceDisplayName(device)" :value="device.id">
                      <span style="float: left">{{ deviceDisplayName(device) }}</span>
                      <span style="float: right; font-size: 12px; color: var(--el-text-color-secondary)">
                        {{ device.online ? '在线' : '离线' }}
                      </span>
                    </el-option>
                  </template>
                </DeviceOptions>
              </el-select>
              <div class="device-quick-bar">
                <el-button size="small" @click="useGlobalSelection">顶栏所选 ({{ devicesStore.selectedIds.length }})</el-button>
                <el-button size="small" @click="selectAllDevices">全部设备</el-button>
                <el-button size="small" @click="selectOnlineDevices">仅在线</el-button>
                <el-button size="small" @click="startForm.device_ids = []">清空</el-button>
                <span class="muted" style="font-size: 12px">
                  已选 {{ startForm.device_ids.length }} 台<span v-if="startForm.device_ids.length === 0">（空=全部）</span>
                </span>
              </div>
            </el-form-item>
          </div>

          <!-- 签到验证方式 -->
          <div class="form-group-card">
            <div class="group-title">签到验证</div>
            <div class="mode-grid">
              <button
                v-for="opt in CHECKIN_MODE_OPTIONS"
                :key="opt.value"
                type="button"
                class="mode-pill"
                :class="{ active: startForm.checkin_mode === opt.value }"
                @click="onCheckinModeSelect(opt.value)"
              >
                <span class="mode-pill-label">{{ opt.label }}</span>
                <span class="mode-pill-desc">{{ opt.desc }}</span>
              </button>
            </div>

            <div v-if="startForm.checkin_mode === 'passcode'" class="mode-detail-box">
              <div class="secret-input-row">
                <el-input
                  v-model="startForm.checkin_secret"
                  placeholder="输入自定义签到口令（如 6285 或 课堂暗号）"
                  maxlength="64"
                  clearable
                />
                <div class="secret-gen-btns">
                  <el-button size="small" @click="startForm.checkin_secret = generateRandomDigits(4)">4位随机</el-button>
                  <el-button size="small" @click="startForm.checkin_secret = generateRandomDigits(6)">6位随机</el-button>
                </div>
              </div>
              <div class="muted sub-hint">不区分大小写；开课后可在页面点击「展示暗号」大字投屏。</div>
            </div>

            <div v-else-if="startForm.checkin_mode === 'gesture'" class="mode-detail-box center-box">
              <GesturePatternPad
                v-model="startForm.checkin_secret"
                :size="isMobile ? 200 : 212"
              />
              <div v-if="startForm.checkin_secret" class="muted sub-hint">
                图案序列：<b>{{ formatGestureSeq(startForm.checkin_secret) }}</b>
              </div>
            </div>
          </div>

          <!-- 考勤规则（开关折叠，保持清爽） -->
          <div class="form-group-card">
            <div class="group-title">考勤规则</div>

            <!-- 1. 自动迟到 -->
            <div class="rule-row">
              <div class="rule-head">
                <div>
                  <div class="rule-name">迟到判定</div>
                  <div class="rule-sub">超过设定时间后签到的学生自动标记迟到</div>
                </div>
                <el-switch v-model="startForm.late_enabled" />
              </div>
              <div v-if="startForm.late_enabled" class="rule-body inline-controls">
                <span>开课后</span>
                <el-input-number v-model="startForm.late_after_min" :min="1" :max="480" size="small" controls-position="right" style="width: 100px" />
                <span>分钟后签到自动记为迟到</span>
              </div>
            </div>

            <!-- 2. 强制全屏置顶签到 -->
            <div class="rule-row">
              <div class="rule-head">
                <div>
                  <div class="rule-name">强制全屏签到</div>
                  <div class="rule-sub">签到窗全屏并定时置顶，可在课堂页随时单机或全员解除</div>
                </div>
                <el-switch v-model="startForm.force_checkin" />
              </div>
              <div v-if="startForm.force_checkin" class="rule-body stack-controls">
                <div class="inline-controls">
                  <span>置顶检查间隔</span>
                  <el-input-number v-model="startForm.force_topmost_interval_sec" :min="1" :max="30" size="small" controls-position="right" style="width: 96px" />
                  <span>秒</span>
                </div>
                <div class="secret-input-row">
                  <el-input
                    v-model="startForm.force_emergency_code"
                    placeholder="本地应急退出口令（选填，断网兜底）"
                    maxlength="32"
                    size="small"
                    clearable
                  />
                  <el-button size="small" @click="startForm.force_emergency_code = generateRandomDigits(6)">生成</el-button>
                </div>
                <div class="muted sub-hint">学生机离线时按 Ctrl+Shift+Alt+U 输入应急口令（或客户端解锁码）退出全屏。</div>
              </div>
            </div>

            <!-- 3. 课堂签退 -->
            <div class="rule-row last">
              <div class="rule-head">
                <div>
                  <div class="rule-name">课堂签退（未签退标早退）</div>
                  <div class="rule-sub">支持快下课自动发起或课堂中随时手动发起</div>
                </div>
                <el-switch v-model="startForm.checkout_enabled" />
              </div>
              <div v-if="startForm.checkout_enabled" class="rule-body stack-controls">
                <div class="inline-controls">
                  <el-radio-group v-model="startForm.checkout_trigger" size="small">
                    <el-radio-button value="auto">下课前自动</el-radio-button>
                    <el-radio-button value="manual">仅手动发起</el-radio-button>
                  </el-radio-group>
                  <template v-if="startForm.checkout_trigger === 'auto'">
                    <span>提前</span>
                    <el-input-number v-model="startForm.checkout_before_end_min" :min="1" :max="120" size="small" controls-position="right" style="width: 92px" />
                    <span>分钟</span>
                  </template>
                </div>

                <div class="mode-grid compact">
                  <button
                    v-for="opt in CHECKOUT_MODE_OPTIONS"
                    :key="opt.value"
                    type="button"
                    class="mode-pill compact"
                    :class="{ active: startForm.checkout_mode === opt.value }"
                    @click="onStartCheckoutModeSelect(opt.value)"
                  >
                    <span class="mode-pill-label">{{ opt.label }}</span>
                  </button>
                </div>

                <div v-if="startForm.checkout_mode === 'passcode'" class="secret-input-row">
                  <el-input
                    v-model="startForm.checkout_secret"
                    placeholder="输入签退口令"
                    maxlength="64"
                    size="small"
                    clearable
                  />
                  <div class="secret-gen-btns">
                    <el-button size="small" @click="startForm.checkout_secret = generateRandomDigits(4)">4位随机</el-button>
                    <el-button
                      v-if="startForm.checkin_mode === 'passcode' && startForm.checkin_secret"
                      size="small"
                      @click="startForm.checkout_secret = startForm.checkin_secret"
                    >同签到</el-button>
                  </div>
                </div>

                <div v-else-if="startForm.checkout_mode === 'gesture'" class="center-box">
                  <GesturePatternPad
                    v-model="startForm.checkout_secret"
                    :size="isMobile ? 192 : 204"
                  />
                  <div class="inline-controls" style="justify-content: center">
                    <span v-if="startForm.checkout_secret" class="muted sub-hint">
                      序列：<b>{{ formatGestureSeq(startForm.checkout_secret) }}</b>
                    </span>
                    <el-button
                      v-if="startForm.checkin_mode === 'gesture' && startForm.checkin_secret"
                      link
                      type="primary"
                      size="small"
                      @click="startForm.checkout_secret = startForm.checkin_secret"
                    >复用签到图案</el-button>
                  </div>
                </div>

                <el-checkbox v-model="startForm.checkout_force" size="small">
                  签退窗口也启用强制全屏置顶
                </el-checkbox>
              </div>
            </div>
          </div>
        </el-form>
      </div>
      <template #footer>
        <div class="dialog-footer-bar">
          <span class="muted cache-badge">配置已自动缓存</span>
          <div class="footer-btns">
            <el-button @click="showStartDialog = false">取消</el-button>
            <el-button type="primary" @click="handleStart" :loading="starting">
              开始上课并发送签到
            </el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 手动发起签退对话框 -->
    <el-dialog v-model="showCheckoutDialog" title="发起课堂签退" width="min(460px, 94vw)">
      <div class="stack-controls">
        <div class="muted" style="font-size: 13px">
          将向当前 <b>{{ stats.bound_count || 0 }}</b> 台已签到设备下发签退弹窗；下课后仍未签退的学生系统将自动标记为早退。
        </div>
        <div class="mode-grid compact">
          <button
            v-for="opt in CHECKOUT_MODE_OPTIONS"
            :key="opt.value"
            type="button"
            class="mode-pill compact"
            :class="{ active: checkoutForm.checkout_mode === opt.value }"
            @click="onManualCheckoutModeSelect(opt.value)"
          >
            <span class="mode-pill-label">{{ opt.label }}</span>
          </button>
        </div>

        <div v-if="checkoutForm.checkout_mode === 'passcode'" class="secret-input-row">
          <el-input
            v-model="checkoutForm.checkout_secret"
            placeholder="输入签退口令"
            maxlength="64"
            clearable
          />
          <div class="secret-gen-btns">
            <el-button size="small" @click="checkoutForm.checkout_secret = generateRandomDigits(4)">4位随机</el-button>
            <el-button size="small" @click="checkoutForm.checkout_secret = generateRandomDigits(6)">6位随机</el-button>
          </div>
        </div>

        <div v-else-if="checkoutForm.checkout_mode === 'gesture'" class="center-box">
          <GesturePatternPad
            v-model="checkoutForm.checkout_secret"
            :size="isMobile ? 200 : 212"
          />
          <div v-if="checkoutForm.checkout_secret" class="muted sub-hint">
            签退图案：<b>{{ formatGestureSeq(checkoutForm.checkout_secret) }}</b>
          </div>
        </div>

        <el-checkbox v-model="checkoutForm.checkout_force">
          签退窗口启用全屏强制置顶
        </el-checkbox>
      </div>
      <template #footer>
        <el-button @click="showCheckoutDialog = false">取消</el-button>
        <el-button type="primary" :loading="startingCheckout" @click="submitStartCheckout">
          立即发起签退
        </el-button>
      </template>
    </el-dialog>

    <!-- 暗号/九宫格大屏展示与修改对话框 -->
    <el-dialog v-model="showSecretDialog" title="课堂暗号展示" width="min(480px, 94vw)">
      <el-tabs v-if="hasCheckinSecret && hasCheckoutSecret" v-model="secretTab" style="margin-top: -10px">
        <el-tab-pane label="签到暗号" name="checkin" />
        <el-tab-pane label="签退暗号" name="checkout" />
      </el-tabs>

      <div class="secret-stage">
        <template v-if="currentDisplayedSecretMode === 'passcode'">
          <div class="secret-kind-label">{{ secretTab === 'checkout' ? '签退口令' : '签到口令' }}</div>
          <div class="secret-big-code">{{ currentDisplayedSecret || '—' }}</div>
          <el-button size="small" @click="copySecret(currentDisplayedSecret)">复制口令</el-button>
        </template>
        <template v-else-if="currentDisplayedSecretMode === 'gesture'">
          <div class="secret-kind-label">{{ secretTab === 'checkout' ? '签退九宫格图案' : '签到九宫格图案' }}</div>
          <GesturePatternPad
            :model-value="currentDisplayedSecret"
            readonly
            :size="isMobile ? 220 : 256"
          />
          <div class="secret-seq-pill">{{ formatGestureSeq(currentDisplayedSecret) }}</div>
        </template>
      </div>

      <div v-if="secretTab === 'checkin' && editingSecret" class="secret-edit-box">
        <div class="group-title">更换当前签到暗号</div>
        <div v-if="activeCheckinMode === 'passcode'" class="secret-input-row">
          <el-input v-model="secretDraft" placeholder="输入新口令" maxlength="64" clearable />
          <el-button size="small" @click="secretDraft = generateRandomDigits(4)">4位随机</el-button>
        </div>
        <div v-else-if="activeCheckinMode === 'gesture'" class="center-box">
          <GesturePatternPad v-model="secretDraft" :size="200" />
        </div>
        <div class="secret-edit-actions">
          <el-button size="small" @click="editingSecret = false">取消</el-button>
          <el-button size="small" type="primary" :loading="savingSecret" @click="submitSecretUpdate">保存新暗号</el-button>
        </div>
      </div>

      <template #footer>
        <div class="dialog-footer-bar">
          <el-button
            v-if="secretTab === 'checkin' && !editingSecret"
            link
            type="primary"
            @click="beginEditSecret"
          >更换签到暗号</el-button>
          <span v-else />
          <el-button type="primary" @click="showSecretDialog = false">关闭</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 编辑当前课堂对话框 -->
    <el-dialog v-model="showEditDialog" title="编辑当前课堂" width="min(500px, 94vw)">
      <el-form :model="editForm" :label-width="isMobile ? undefined : '90px'" :label-position="isMobile ? 'top' : 'right'">
        <el-form-item label="课堂名称">
          <el-input v-model="editForm.title" placeholder="如: 第3节 数学课" maxlength="100" />
        </el-form-item>
        <el-form-item label="班级">
          <el-select
            v-model="editForm.class_names"
            multiple
            filterable
            allow-create
            default-first-option
            clearable
            placeholder="如: 高一(1)班（可多选并班上课）"
            style="width: 100%"
            @visible-change="(v: boolean) => v && refreshClasses()"
          >
            <el-option v-for="c in classList" :key="c" :label="c" :value="c" />
          </el-select>
          <div class="muted" style="font-size: 12px">
            切换班级会重建应到名册（多班取并集去重）；已签到的学生保留（作为临时插班）。
          </div>
        </el-form-item>
        <el-form-item label="上课时间">
          <el-date-picker
            v-model="editForm.started_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm:ss"
            placeholder="选择上课时间"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="下课时间">
          <el-date-picker
            v-model="editForm.expires_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm:ss"
            placeholder="选择下课截止时间"
            :disabled-date="disablePastDate"
            style="width: 100%"
          />
          <div class="muted" style="font-size: 12px">必须晚于当前时间，否则课堂会立即结束。</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showEditDialog = false">取消</el-button>
        <el-button type="primary" @click="submitEdit" :loading="editing">保存</el-button>
      </template>
    </el-dialog>

    <!-- 补课标记对话框 -->
    <MakeupPickerDialog
      v-if="activeSession"
      v-model="makeupPicker.visible"
      :session-id="activeSession.id"
      :student-id="makeupPicker.studentId"
      :student-name="makeupPicker.studentName"
      @done="loadDetail(activeSession!.id)"
    />

    <!-- 批量补课标记对话框 -->
    <BatchMakeupPickerDialog
      v-model="showBatchMakeup"
      :session-id="activeSession?.id || 0"
      :students="batchMakeupStudents"
      :candidates="batchMakeupCandidates"
      @done="loadActive"
    />

    <!-- 座位图空位右键「指定签到」：选学生绑定到该设备 -->
    <AssignCheckinDialog
      v-model="assignSeatDlg.visible"
      :device-id="assignSeatDlg.deviceId"
      :device-name="assignSeatDlg.deviceName"
      @done="loadActive"
    />
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'ClassSession' })
import { ref, computed, reactive, watch, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { School } from '@element-plus/icons-vue'
import { UiCard, UiButton, UiIcon } from '@/components/ui'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName, deviceNameWithId } from '@/api/devices'
import { useDeviceLayoutStore, sortDeviceList } from '@/stores/deviceLayout'
import {
  startClassSession,
  getActiveSession,
  getSessionDetail,
  closeSession,
  unbindStudent,
  resendCheckin,
  cancelForceCheckin,
  updateCheckinSecret,
  startCheckout,
  closeCheckout,
  resendCheckout,
  proxyCheckout,
  downloadSessionCsv,
  markAttendance,
  setAttendanceNote,
  editSession,
  unmarkMakeup,
  type CheckinMode,
  type CheckoutMode,
  type CheckoutTrigger,
  type ClassSession,
  type SessionBinding,
  type SessionAuditEvent,
  type SessionStats,
  type RosterEntry,
  type RosterManualStatus,
  type EditSessionRequest,
  type CapacityWarning,
  listCommonMakeupCandidates,
  batchUnbind,
  batchMarkAttendance,
  type CommonMakeupCandidate,
} from '@/api/classSession'
import { listStudentClasses, listStudents } from '@/api/students'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import MakeupPickerDialog from '@/components/common/MakeupPickerDialog.vue'
import BatchMakeupPickerDialog from '@/components/common/BatchMakeupPickerDialog.vue'
import AssignCheckinDialog from '@/components/common/AssignCheckinDialog.vue'
import LiveSeatBoard from '@/components/classroom/LiveSeatBoard.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import GesturePatternPad from '@/student/components/GesturePatternPad.vue'
import {
  fetchServerCheckinPrefs,
  generateRandomDigits,
  loadLocalCheckinPrefs,
  persistCheckinPrefs,
  type CheckinCachedPrefs,
} from '@/composables/useCheckinPrefs'
import { useIsMobile } from '@/utils/responsive'
import type { BoardSeat } from '@/components/classroom/SeatCell.vue'

const isMobile = useIsMobile(900)
const devicesStore = useDevicesStore()
const layout = useDeviceLayoutStore()

// State
const activeSession = ref<ClassSession | null>(null)
const activeBindings = ref<SessionBinding[]>([])
const unboundDeviceIds = ref<string[]>([])
const forceExemptDeviceIds = ref<string[]>([])
const auditEvents = ref<SessionAuditEvent[]>([])
const stats = ref<SessionStats>({ target_count: 0, bound_count: 0, unbound_count: 0 })
const infoTab = ref('extras')
const roster = ref<RosterEntry[]>([])
const extras = ref<SessionBinding[]>([])

const showStartDialog = ref(false)
const showEditDialog = ref(false)
const showCheckoutDialog = ref(false)
const showSecretDialog = ref(false)
const showEmergencyCode = ref(false)
const starting = ref(false)
const closing = ref(false)
const resending = ref(false)
const editing = ref(false)
const cancellingForce = ref(false)
const startingCheckout = ref(false)
const closingCheckout = ref(false)
const resendingCheckout = ref(false)
const secretTab = ref<'checkin' | 'checkout'>('checkin')
const editingSecret = ref(false)
const secretDraft = ref('')
const savingSecret = ref(false)

const editForm = ref({
  title: '',
  class_names: [] as string[],
  started_at: '' as string,
  expires_at: '' as string,
})

/** 从 session 行取有效班级列表：class_names JSON 优先，空则回退单值 class_name。 */
function classNamesOf(s: { class_name?: string; class_names?: string } | null | undefined): string[] {
  if (!s) return []
  try {
    const v = JSON.parse(s.class_names || '[]')
    if (Array.isArray(v) && v.length) return v.map(String)
  } catch { /* 旧行/无列 → 回退单值 */ }
  return s.class_name ? [s.class_name] : []
}

// 本会话内忽略过的"建议切换班级"提示，避免刷屏
const dismissedSuggestionSessionIds = new Set<number>()
let suggestionPromptOpen = false

const CHECKIN_MODE_OPTIONS: { value: CheckinMode; label: string; desc: string }[] = [
  { value: 'password', label: '个人密码', desc: '学号 + 学生密码' },
  { value: 'none', label: '无密码', desc: '仅输入学号' },
  { value: 'passcode', label: '教师口令', desc: '自定义/随机暗号' },
  { value: 'gesture', label: '九宫格', desc: '绘制手势图案' },
]

const CHECKOUT_MODE_OPTIONS: { value: CheckoutMode; label: string }[] = [
  { value: 'button', label: '一键按钮' },
  { value: 'password', label: '个人密码' },
  { value: 'passcode', label: '教师口令' },
  { value: 'gesture', label: '九宫格' },
]

function checkinModeLabel(mode?: string): string {
  switch (mode) {
    case 'none': return '无密码签到'
    case 'passcode': return '口令签到'
    case 'gesture': return '九宫格签到'
    default: return '密码签到'
  }
}

function checkoutModeLabel(mode?: string): string {
  switch (mode) {
    case 'password': return '个人密码签退'
    case 'passcode': return '口令签退'
    case 'gesture': return '九宫格签退'
    default: return '一键签退'
  }
}

function formatGestureSeq(raw?: string): string {
  if (!raw) return ''
  return raw.split('-').filter(Boolean).join(' → ')
}

const initialPrefs = loadLocalCheckinPrefs()
const startForm = ref({
  title: '',
  class_names: [] as string[],
  expires_in_min: initialPrefs.expires_in_min,
  device_ids: [] as string[],
  checkin_mode: initialPrefs.checkin_mode as CheckinMode,
  checkin_secret: initialPrefs.checkin_secret,
  late_enabled: initialPrefs.late_enabled,
  late_after_min: initialPrefs.late_after_min,
  force_checkin: initialPrefs.force_checkin,
  force_topmost_interval_sec: initialPrefs.force_topmost_interval_sec,
  force_emergency_code: initialPrefs.force_emergency_code,
  checkout_enabled: initialPrefs.checkout_enabled,
  checkout_trigger: initialPrefs.checkout_trigger as CheckoutTrigger,
  checkout_before_end_min: initialPrefs.checkout_before_end_min,
  checkout_mode: initialPrefs.checkout_mode as CheckoutMode,
  checkout_secret: initialPrefs.checkout_secret,
  checkout_force: initialPrefs.checkout_force,
})

const checkoutForm = ref({
  checkout_mode: initialPrefs.checkout_mode as CheckoutMode,
  checkout_secret: initialPrefs.checkout_secret,
  checkout_force: initialPrefs.checkout_force,
})

function extractPrefsFromForm(): CheckinCachedPrefs {
  const f = startForm.value
  return {
    expires_in_min: Number(f.expires_in_min) || 45,
    checkin_mode: f.checkin_mode,
    checkin_secret: f.checkin_secret,
    late_enabled: Boolean(f.late_enabled),
    late_after_min: Number(f.late_after_min) || 10,
    force_checkin: Boolean(f.force_checkin),
    force_topmost_interval_sec: Number(f.force_topmost_interval_sec) || 3,
    force_emergency_code: f.force_emergency_code,
    checkout_enabled: Boolean(f.checkout_enabled),
    checkout_trigger: f.checkout_trigger,
    checkout_before_end_min: Number(f.checkout_before_end_min) || 5,
    checkout_mode: f.checkout_mode,
    checkout_secret: f.checkout_secret,
    checkout_force: Boolean(f.checkout_force),
  }
}

let hydratingPrefs = false
watch(
  () => [
    startForm.value.expires_in_min,
    startForm.value.checkin_mode,
    startForm.value.checkin_secret,
    startForm.value.late_enabled,
    startForm.value.late_after_min,
    startForm.value.force_checkin,
    startForm.value.force_topmost_interval_sec,
    startForm.value.force_emergency_code,
    startForm.value.checkout_enabled,
    startForm.value.checkout_trigger,
    startForm.value.checkout_before_end_min,
    startForm.value.checkout_mode,
    startForm.value.checkout_secret,
    startForm.value.checkout_force,
  ],
  () => {
    if (hydratingPrefs) return
    persistCheckinPrefs(extractPrefsFromForm())
  },
)

function applyCachedPrefs(p: CheckinCachedPrefs) {
  hydratingPrefs = true
  startForm.value.expires_in_min = p.expires_in_min
  startForm.value.checkin_mode = p.checkin_mode
  startForm.value.checkin_secret = p.checkin_secret
  startForm.value.late_enabled = p.late_enabled
  startForm.value.late_after_min = p.late_after_min
  startForm.value.force_checkin = p.force_checkin
  startForm.value.force_topmost_interval_sec = p.force_topmost_interval_sec
  startForm.value.force_emergency_code = p.force_emergency_code
  startForm.value.checkout_enabled = p.checkout_enabled
  startForm.value.checkout_trigger = p.checkout_trigger
  startForm.value.checkout_before_end_min = p.checkout_before_end_min
  startForm.value.checkout_mode = p.checkout_mode
  startForm.value.checkout_secret = p.checkout_secret
  startForm.value.checkout_force = p.checkout_force
  hydratingPrefs = false
}

function onCheckinModeSelect(mode: CheckinMode) {
  if (startForm.value.checkin_mode === mode) return
  startForm.value.checkin_mode = mode
  startForm.value.checkin_secret = mode === 'passcode' ? generateRandomDigits(4) : ''
}

function onStartCheckoutModeSelect(mode: CheckoutMode) {
  if (startForm.value.checkout_mode === mode) return
  startForm.value.checkout_mode = mode
  startForm.value.checkout_secret = mode === 'passcode' ? generateRandomDigits(4) : ''
}

function onManualCheckoutModeSelect(mode: CheckoutMode) {
  if (checkoutForm.value.checkout_mode === mode) return
  checkoutForm.value.checkout_mode = mode
  checkoutForm.value.checkout_secret = mode === 'passcode' ? generateRandomDigits(4) : ''
}

const activeCheckinMode = computed<CheckinMode>(() => {
  const s = activeSession.value
  if (!s) return 'password'
  if (s.checkin_mode && ['none', 'password', 'passcode', 'gesture'].includes(s.checkin_mode)) {
    return s.checkin_mode as CheckinMode
  }
  return Number(s.require_password ?? 1) ? 'password' : 'none'
})

const checkoutStatus = computed<'none' | 'open' | 'closed'>(() => {
  const raw = String(activeSession.value?.checkout_status || 'none').toLowerCase()
  if (raw === 'open' || raw === 'closed') return raw
  return 'none'
})

const isForceActive = computed(() => {
  const s = activeSession.value
  if (!s) return false
  return Boolean(Number(s.force_checkin || 0)) || (checkoutStatus.value === 'open' && Boolean(Number(s.checkout_force || 0)))
})

const hasCheckinSecret = computed(() =>
  activeCheckinMode.value === 'passcode' || activeCheckinMode.value === 'gesture',
)

const hasCheckoutSecret = computed(() => {
  const s = activeSession.value
  if (!s) return false
  return checkoutStatus.value === 'open' && (s.checkout_mode === 'passcode' || s.checkout_mode === 'gesture')
})

const hasAnySecret = computed(() => hasCheckinSecret.value || hasCheckoutSecret.value)

const currentDisplayedSecretMode = computed(() => {
  if (secretTab.value === 'checkout') return activeSession.value?.checkout_mode || 'button'
  return activeCheckinMode.value
})

const currentDisplayedSecret = computed(() => {
  if (secretTab.value === 'checkout') return String(activeSession.value?.checkout_secret || '')
  return String(activeSession.value?.checkin_secret || '')
})

const closeConfirmText = computed(() => {
  const s = activeSession.value
  if (!s) return '确定下课？所有签到绑定将解除。'
  if (checkoutStatus.value === 'open') {
    const pending = stats.value.checkout_pending_count || 0
    if (pending > 0) {
      return `还有 ${pending} 名已签到学生未签退，下课后将自动标记为早退。确定下课？`
    }
    return '所有已签到学生均已签退，确定下课？'
  }
  if (s.checkout_enabled && checkoutStatus.value === 'none') {
    return '尚未发起签退，直接下课不会自动标记早退。确定立即下课？'
  }
  return '确定下课？所有签到绑定将解除。'
})

const classesGuard = createLatestRequest()
const rosterPreviewGuard = createLatestRequest()
const sessionGuard = createLatestRequest()
const batchMakeupGuard = createLatestRequest()

const classList = ref<string[]>([])
const refreshClasses = createOnDemandRefresh(async () => {
  const token = classesGuard.next()
  const r = await listStudentClasses()
  if (!classesGuard.isCurrent(token)) return
  if (r && r.ok) classList.value = r.classes
})
const rosterPreviewCount = ref(0)
const rosterPreviewLoading = ref(false)
const rosterPreviewFetched = ref(false)
let previewDebounce: ReturnType<typeof setTimeout> | null = null

watch(showStartDialog, (open) => {
  if (!open) {
    if (previewDebounce) {
      clearTimeout(previewDebounce)
      previewDebounce = null
    }
    rosterPreviewGuard.invalidate()
    rosterPreviewLoading.value = false
  }
})

function onClassNamesChange() {
  if (previewDebounce) {
    clearTimeout(previewDebounce)
    previewDebounce = null
  }
  const classes = startForm.value.class_names.map(c => c.trim()).filter(Boolean)
  if (!classes.length) {
    rosterPreviewGuard.invalidate()
    rosterPreviewLoading.value = false
    rosterPreviewCount.value = 0
    rosterPreviewFetched.value = false
    return
  }
  previewDebounce = setTimeout(async () => {
    const token = rosterPreviewGuard.next()
    rosterPreviewLoading.value = true
    try {
      // 并班：逐班拉学生后按学号去重（同一学生可同属多个班，只算一次）
      const results = await Promise.all(
        classes.map(c => listStudents({ class_name: c, status: 'active', limit: 500 })),
      )
      if (!rosterPreviewGuard.isCurrent(token)) return
      const ids = new Set<string>()
      for (const res of results) {
        if (res.ok) for (const s of res.students) ids.add(s.student_id)
      }
      rosterPreviewCount.value = ids.size
      rosterPreviewFetched.value = true
    } catch {
      if (!rosterPreviewGuard.isCurrent(token)) return
      rosterPreviewCount.value = 0
      rosterPreviewFetched.value = true
    } finally {
      if (rosterPreviewGuard.isCurrent(token)) {
        rosterPreviewLoading.value = false
      }
    }
  }, 250)
}

async function loadClassList() {
  const token = classesGuard.next()
  try {
    const res = await listStudentClasses()
    if (!classesGuard.isCurrent(token)) return
    if (res.ok) classList.value = res.classes
  } catch {
    // ignore
  }
}

function onDurationChange(val: number | string) {
  const n = Math.floor(Number(val))
  if (!Number.isFinite(n) || n <= 0) {
    startForm.value.expires_in_min = 45
  } else {
    startForm.value.expires_in_min = Math.max(1, Math.min(n, 720))
  }
}

let pollTimer: ReturnType<typeof setInterval> | null = null

const eventTypeMap: Record<string, { label: string; type: string }> = {
  start: { label: '开课', type: 'success' },
  checkin: { label: '签到', type: '' },
  checkout: { label: '签退', type: 'success' },
  teacher_checkout: { label: '代签退', type: 'success' },
  checkout_start: { label: '发起签退', type: 'primary' },
  checkout_close: { label: '结束签退', type: 'info' },
  force_checkin_cancel_all: { label: '解除全员强制', type: 'warning' },
  force_checkin_cancel_device: { label: '取消单机强制', type: 'warning' },
  checkin_secret_update: { label: '更换暗号', type: 'info' },
  unbind: { label: '解绑', type: 'warning' },
  close: { label: '下课', type: 'info' },
  auto_close: { label: '自动结束', type: 'info' },
  auto_mark_absent: { label: '自动缺勤', type: 'warning' },
  auto_mark_late: { label: '自动迟到', type: 'warning' },
  auto_mark_early_leave: { label: '自动早退', type: 'warning' },
  mark_attendance: { label: '标记考勤', type: '' },
  note_edit: { label: '备注', type: '' },
  export: { label: '导出', type: '' },
}

// Computed
const unboundDevices = computed(() => {
  return unboundDeviceIds.value.map(id => {
    const d = devicesStore.devices.find(dev => dev.id === id)
    return d ? { id: d.id, name: deviceDisplayName(d), online: d.online } : { id, name: id, online: false }
  })
})

// 设备标识(计算机名(设备id)，不含学生名)：用于已单独显示学生姓名的列/座位，避免学生名重复
function deviceIdentById(deviceId: string): string {
  const d = devicesStore.devices.find(dev => dev.id === deviceId)
  return d ? deviceNameWithId(d) : deviceId
}

function formatDetail(json: string): string {
  try {
    const obj = JSON.parse(json)
    return Object.entries(obj).map(([k, v]) => `${k}=${v}`).join(', ')
  } catch {
    return json
  }
}

// ── 座位板：把名册 / 绑定统一成座位模型，喂给 LiveSeatBoard ──
function fmtTime(v?: string): string {
  if (!v) return ''
  return String(v).replace('T', ' ').slice(11, 16)
}

// 设备在座位图中的名次。座位图代表物理机位，顺序必须稳定 —— 只按
// 名称 / 自定义 排；不联动仪表盘的 智能/电量/签到时间（那些会把已签到
// 的座位排到前面，学生一签到座位就"跳位"，空位也对不上真实机位）。
const deviceRank = computed<Map<string, number>>(() => {
  const mode = layout.sortMode === 'custom' && layout.customOrder.length ? 'custom' : 'name'
  const ordered = sortDeviceList(
    devicesStore.devices,
    { sortMode: mode, sortDir: layout.sortDir, customOrder: layout.customOrder },
    { checkedInDeviceIdSet: new Set<string>(), checkedInBoundAt: {} },
  )
  return new Map(ordered.map((d, i) => [d.id, i]))
})

const boardSeats = computed<BoardSeat[]>(() => {
  const rank = deviceRank.value
  const exemptSet = new Set(forceExemptDeviceIds.value)
  const sessionForce = Boolean(Number(activeSession.value?.force_checkin || 0))
  const isCoOpen = checkoutStatus.value === 'open'
  const seats: BoardSeat[] = []
  if (roster.value.length > 0) {
    // 有名册：每个应到学生一个座位（含未签到、请假、补课等状态）。
    roster.value.forEach((r) => {
      seats.push({
        key: r.student_id, no: 0,
        name: r.student_name || r.student_id, sub: r.student_id,
        statusKey: r.display_status,
        device: r.device_id ? deviceIdentById(r.device_id) : '',
        time: fmtTime(r.bound_at), mode: 'roster',
        studentId: r.student_id, deviceId: r.device_id || '',
        hasBinding: !!r.has_checkin,
        checkedOutAt: r.checked_out_at ? fmtTime(r.checked_out_at) : '',
        checkoutOpen: isCoOpen,
        raw: r,
      })
    })
    // 历史临时签到（不在名册）的学生也画在其设备座位上，便于查看和纠错。
    extras.value.forEach((b, i) => {
      seats.push({
        key: 'x-' + (b.student_id || b.device_id || i), no: 0,
        name: b.student_name || b.student_id, sub: b.student_id,
        statusKey: 'present',
        device: b.device_id ? deviceIdentById(b.device_id) : '',
        time: fmtTime(b.bound_at), mode: 'extra',
        studentId: b.student_id, deviceId: b.device_id || '',
        hasBinding: true,
        checkedOutAt: b.checked_out_at ? fmtTime(b.checked_out_at) : '',
        checkoutOpen: isCoOpen,
        raw: b,
      })
    })
    // 未被任何人签到的目标设备也占一个座位（空位），老师可据此定位哪个座位空着；
    // 是否显示由 LiveSeatBoard 内的「显示未签到设备」开关控制。
    unboundDevices.value.forEach((d) => {
      seats.push({
        key: 'u-' + d.id, no: 0, name: d.name, sub: d.id,
        statusKey: 'pending', device: d.name, time: '',
        mode: 'device-unbound', studentId: '', deviceId: d.id,
        hasBinding: false,
        forceActive: sessionForce && !exemptSet.has(d.id),
        raw: d,
      })
    })
  } else {
    // 无名册（仅按设备签到）：已绑定 = 已签到，未绑定设备 = 未签到。
    activeBindings.value.forEach((b, i) => {
      seats.push({
        key: 'b-' + (b.device_id || i), no: 0,
        name: b.student_name || deviceIdentById(b.device_id),
        sub: deviceIdentById(b.device_id), statusKey: 'present',
        device: deviceIdentById(b.device_id), time: fmtTime(b.bound_at),
        mode: 'device-bound', studentId: b.student_id, deviceId: b.device_id,
        hasBinding: true,
        checkedOutAt: b.checked_out_at ? fmtTime(b.checked_out_at) : '',
        checkoutOpen: isCoOpen,
        raw: b,
      })
    })
    unboundDevices.value.forEach((d) => {
      seats.push({
        key: 'u-' + d.id, no: 0, name: d.name, sub: d.id,
        statusKey: 'pending', device: d.name, time: '',
        mode: 'device-unbound', studentId: '', deviceId: d.id,
        hasBinding: false,
        forceActive: sessionForce && !exemptSet.has(d.id),
        raw: d,
      })
    })
  }
  // 按设备名次排座；无设备（未签到学生）沉底，同名次按学生名自然序。
  const rankOf = (s: BoardSeat) =>
    s.deviceId && rank.has(s.deviceId) ? (rank.get(s.deviceId) as number) : Number.MAX_SAFE_INTEGER
  seats.sort((a, b) => {
    const r = rankOf(a) - rankOf(b)
    if (r !== 0) return r
    return String(a.name).localeCompare(String(b.name), undefined, { numeric: true, sensitivity: 'base' })
  })
  seats.forEach((s, i) => { s.no = i + 1 })
  return seats
})

const boardStats = computed(() => {
  const st = stats.value
  const hasRoster = (st.roster_total || 0) > 0
  const total = hasRoster ? (st.roster_total || 0) : (st.target_count || 0)
  // 有名册时按名册口径统计：bound_count 含临时签到（不在名册的学生），
  // 直接用它当分子会把出勤率算超（分母只有名册人数）。
  // 实到 = 名册内已签到 + 迟到 + 早退 + 补课；临时签到单独计数不进出勤率。
  const present = hasRoster ? (st.roster_present || 0) : (st.bound_count || 0)
  const attended = hasRoster
    ? (st.roster_present || 0) + (st.roster_late || 0) + (st.roster_early_leave || 0) + (st.roster_makeup || 0)
    : (st.bound_count || 0)
  return {
    hasRoster,
    total,
    present,
    attended,
    pending: hasRoster ? (st.roster_pending || 0) : (st.unbound_count || 0),
    absent: st.roster_absent || 0,
    late: st.roster_late || 0,
    leave: st.roster_leave || 0,
    early_leave: st.roster_early_leave || 0,
    makeup: st.roster_makeup || 0,
    extras: st.extras_count || 0,
    rate: total ? Math.min(100, Math.round((attended / total) * 100)) : 0,
  }
})

function onBoardCommand({ cmd, seat }: { cmd: string; seat: BoardSeat }) {
  switch (cmd) {
    case 'present':
    case 'late':
    case 'early_leave':
    case 'leave':
    case 'absent':
    case 'auto':
      handleMarkAttendance(seat.studentId, cmd as RosterManualStatus)
      break
    case 'note':
      handleEditSeatNote(seat)
      break
    case 'makeup':
      openMakeupPicker(seat.raw)
      break
    case 'unmakeup':
      handleUnmarkMakeup(seat.studentId)
      break
    case 'unbind':
      handleUnbind(seat.studentId, seat.name)
      break
    case 'assign':
      openAssignSeatDialog(seat.deviceId)
      break
    case 'resend':
      handleResendOne(seat.deviceId)
      break
    case 'cancel-force':
      handleCancelForceDevices([seat.deviceId])
      break
    case 'proxy-checkout':
      handleProxyCheckout([seat.studentId])
      break
    case 'resend-checkout':
      handleResendCheckout([seat.deviceId])
      break
  }
}

// ── 座位图空位「指定签到」：选学生绑定到该设备（走 /assign 全副作用链路） ──
const assignSeatDlg = reactive({ visible: false, deviceId: '', deviceName: '' })

function openAssignSeatDialog(deviceId: string) {
  if (!deviceId) return
  const d = devicesStore.devices.find((x) => x.id === deviceId)
  assignSeatDlg.deviceId = deviceId
  assignSeatDlg.deviceName = d ? deviceDisplayName(d) : deviceId
  assignSeatDlg.visible = true
}

// ── 批量补课弹窗状态 ──
const showBatchMakeup = ref(false)
const batchMakeupStudents = ref<{ id: string; name: string }[]>([])
const batchMakeupCandidates = ref<CommonMakeupCandidate[]>([])

async function onBatch({ cmd, seats }: { cmd: string; seats: BoardSeat[] }) {
  if (!activeSession.value) return
  const sid = activeSession.value.id

  if (cmd === 'makeup') {
    const present = seats.filter(s => s.statusKey === 'present' && s.studentId)
    const uniq = present.filter((s, i, a) => a.findIndex(x => x.studentId === s.studentId) === i)
    const ids = uniq.map(s => s.studentId)
    if (!ids.length) { ElMessage.warning('请选择已签到的学生'); return }
    const token = batchMakeupGuard.next()
    try {
      const res = await listCommonMakeupCandidates({ session_id: sid, student_ids: ids })
      if (!batchMakeupGuard.isCurrent(token) || activeSession.value?.id !== sid) return
      if (!res.items.length) { ElMessage.warning('所选学生无相同缺课记录'); return }
      batchMakeupStudents.value = uniq.map(s => ({ id: s.studentId, name: s.name }))
      batchMakeupCandidates.value = res.items
      showBatchMakeup.value = true
    } catch (e: any) {
      if (!batchMakeupGuard.isCurrent(token)) return
      ElMessage.error(e?.message || '查询缺课记录失败')
    }
    return
  }

  if (cmd === 'unbind') {
    const ids = [...new Set(seats.filter(s => s.hasBinding && s.studentId).map(s => s.studentId))]
    if (!ids.length) { ElMessage.warning('选中项无可解绑的签到'); return }
    try {
      await ElMessageBox.confirm(`确认解绑选中的 ${ids.length} 名学生?`, '批量解绑', { type: 'warning' })
    } catch { return }
    try {
      const res = await batchUnbind(sid, ids)
      ElMessage.success(`已解绑 ${res.unbound.length} 人${res.skipped.length ? `，跳过 ${res.skipped.length}` : ''}`)
      await loadActive()
    } catch (e: any) {
      ElMessage.error(e?.message || '解绑失败')
    }
    return
  }

  if (cmd === 'proxy-checkout') {
    const ids = [...new Set(seats.filter(s => s.hasBinding && s.studentId && !s.checkedOutAt).map(s => s.studentId))]
    if (!ids.length) { ElMessage.warning('选中项无待签退学生'); return }
    await handleProxyCheckout(ids)
    return
  }

  if (cmd === 'cancel-force') {
    const ids = [...new Set(seats.filter(s => s.forceActive && s.deviceId).map(s => s.deviceId))]
    if (!ids.length) { ElMessage.warning('选中项无可解除的强制设备'); return }
    await handleCancelForceDevices(ids)
    return
  }

  if (['present', 'leave', 'absent', 'late', 'early_leave', 'auto'].includes(cmd)) {
    const ids = [...new Set(seats.filter(s => s.mode === 'roster' && s.studentId).map(s => s.studentId))]
    if (!ids.length) { ElMessage.warning('选中项无可标记的名册学生'); return }
    try {
      const res = await batchMarkAttendance(sid, ids, cmd as any)
      ElMessage.success(`已标记 ${res.marked.length} 人${res.skipped.length ? `，跳过 ${res.skipped.length}` : ''}`)
      await loadActive()
    } catch (e: any) {
      ElMessage.error(e?.message || '标记失败')
    }
  }
}

// 临时签到清空后,若当前停在「临时签到」标签则回退到「审计日志」。
watch([extras, auditEvents], () => {
  if (infoTab.value === 'extras' && extras.value.length === 0) infoTab.value = 'audit'
})

// Actions
async function loadActive() {
  const token = sessionGuard.next()
  try {
    const res = await getActiveSession() as any
    if (!sessionGuard.isCurrent(token)) return
    if (res.active && res.session) {
      activeSession.value = res.session
      activeBindings.value = res.bindings || []
      stats.value = res.stats || { target_count: 0, bound_count: 0, unbound_count: 0 }
      // 需要进一步获取详情
      await loadDetail(res.session.id)
    } else {
      clearActiveSession()
    }
  } catch {
    // ignore
  }
}

async function loadDetail(sessionId: number) {
  const token = sessionGuard.next()
  try {
    const res = await getSessionDetail(sessionId) as any
    if (!sessionGuard.isCurrent(token)) return
    if (res.ok) {
      // 课堂可能已被服务端到点自动下课（get_class_session_detail 惰性 auto-close
      // 过期会话）。此时 status 不再是 'active'，必须清空"正在上课"视图，否则轮询
      // 把已结束的课堂照样写回 activeSession，UI 一直显示在上课。
      if (res.session && res.session.status !== 'active') {
        const wasActive = !!activeSession.value
        clearActiveSession()
        if (wasActive) {
          ElMessage.info('课堂已结束')
          devicesStore.refreshCheckinSession()
        }
        return
      }
      activeSession.value = res.session
      activeBindings.value = res.active_bindings || []
      unboundDeviceIds.value = res.unbound_device_ids || []
      forceExemptDeviceIds.value = res.force_exempt_device_ids || []
      auditEvents.value = res.audit_events || []
      roster.value = res.roster || []
      extras.value = res.extras || []
      stats.value = res.stats || stats.value
    }
  } catch {
    // ignore
  }
}

function clearActiveSession() {
  batchMakeupGuard.invalidate()
  activeSession.value = null
  activeBindings.value = []
  unboundDeviceIds.value = []
  forceExemptDeviceIds.value = []
  auditEvents.value = []
  roster.value = []
  extras.value = []
  stats.value = { target_count: 0, bound_count: 0, unbound_count: 0 }
}

// 打开开课对话框：默认跟随顶栏全局设备选择器（devicesStore.selectedIds）。
// 顶栏未选任何设备时留空 —— handleStart 会回退为「全部设备」。
function openStartDialog() {
  startForm.value.device_ids = [...devicesStore.selectedIds]
  showStartDialog.value = true
}

// 把顶栏「已选设备」拉到本对话框（用户在对话框里手动重新同步一次）。
function useGlobalSelection() {
  startForm.value.device_ids = [...devicesStore.selectedIds]
}

function selectAllDevices() {
  // 范围展开走偏好感知(默认剔除大屏);对话框里手动勾选大屏仍然放行
  startForm.value.device_ids = devicesStore.commandTargetIds(devicesStore.devices)
}
function selectOnlineDevices() {
  startForm.value.device_ids = devicesStore.commandTargetIds(devicesStore.devices.filter(d => d.online))
}

/** 并班容量警告确认框；用户点「仍要开课」→ true（带 force 重提交）。 */
async function confirmCapacity(cap: CapacityWarning): Promise<boolean> {
  try {
    await ElMessageBox.confirm(
      `班级共 ${cap.student_count} 名学生（多班已去重），目标设备只有 ${cap.device_count} 台，`
      + `多出 ${cap.overflow} 人没有设备可用。\n`
      + `如执意开课，多出的学生仍会出现在考勤名册与座位图中（无设备占位，可正常标记考勤）。`,
      '设备数量不足',
      { confirmButtonText: '仍要开课', cancelButtonText: '返回调整', type: 'warning' },
    )
    return true
  } catch { return false }
}

async function handleStart() {
  if (startForm.value.device_ids.length === 0) {
    // 必须含离线设备：classroom.checkin sync provider 只会给 target 列表里的设备补发签到弹窗，仅选在线则离线机重新上线后收不到。
    selectAllDevices()
    if (startForm.value.device_ids.length === 0) {
      ElMessage.warning('没有可选的设备')
      return
    }
  }
  const minutes = Math.floor(Number(startForm.value.expires_in_min))
  if (!Number.isFinite(minutes) || minutes <= 0) {
    ElMessage.warning('请输入有效的时长（分钟）')
    return
  }

  // 验证暗号 / 九宫格完整性
  const f = startForm.value
  if (f.checkin_mode === 'passcode' && !f.checkin_secret.trim()) {
    ElMessage.warning('请输入签到口令（或点随机生成）')
    return
  }
  if (f.checkin_mode === 'gesture' && f.checkin_secret.split('-').filter(Boolean).length < 4) {
    ElMessage.warning('请绘制至少连接 4 个点的签到九宫格图案')
    return
  }
  if (f.checkout_enabled) {
    if (f.checkout_mode === 'passcode' && !f.checkout_secret.trim()) {
      ElMessage.warning('请输入签退口令（或点随机生成）')
      return
    }
    if (f.checkout_mode === 'gesture' && f.checkout_secret.split('-').filter(Boolean).length < 4) {
      ElMessage.warning('请绘制至少连接 4 个点的签退九宫格图案')
      return
    }
  }

  persistCheckinPrefs(extractPrefsFromForm(), true)

  const commonOpts = {
    title: f.title,
    class_names: f.class_names,
    expires_in_sec: minutes * 60,
    device_ids: f.device_ids,
    require_password: f.checkin_mode === 'password',
    checkin_mode: f.checkin_mode,
    checkin_secret: f.checkin_mode === 'passcode' || f.checkin_mode === 'gesture' ? f.checkin_secret.trim() : '',
    late_after_min: f.late_enabled ? Math.max(1, Math.floor(Number(f.late_after_min) || 10)) : 0,
    force_checkin: Boolean(f.force_checkin),
    force_topmost_interval_sec: Math.max(1, Math.min(30, Math.floor(Number(f.force_topmost_interval_sec) || 3))),
    force_emergency_code: f.force_checkin ? f.force_emergency_code.trim() : '',
    checkout_enabled: Boolean(f.checkout_enabled),
    checkout_trigger: f.checkout_trigger,
    checkout_before_end_min: Math.max(1, Math.min(120, Math.floor(Number(f.checkout_before_end_min) || 5))),
    checkout_mode: f.checkout_mode,
    checkout_secret: f.checkout_enabled && (f.checkout_mode === 'passcode' || f.checkout_mode === 'gesture')
      ? f.checkout_secret.trim()
      : '',
    checkout_force: Boolean(f.checkout_enabled && f.checkout_force),
  }

  starting.value = true
  try {
    const payload = { ...commonOpts }
    let res = await startClassSession(payload)
    if (res && res.ok === false && res.capacity) {
      const go = await confirmCapacity(res.capacity)
      if (!go) { starting.value = false; return }
      res = await startClassSession({ ...payload, force: true })
    }
    ElMessage.success('开课成功，签到指令已发送')
    showStartDialog.value = false
    await loadActive()
    await devicesStore.fetchDevices()
    await devicesStore.refreshCheckinSession()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '开课失败')
  } finally {
    starting.value = false
  }
}

async function handleClose() {
  if (!activeSession.value) return
  const closingSessionId = activeSession.value.id
  closing.value = true
  try {
    await closeSession(closingSessionId, '下课')
    sessionGuard.invalidate()
    batchMakeupGuard.invalidate()
    ElMessage.success('已下课')
    activeSession.value = null
    activeBindings.value = []
    unboundDeviceIds.value = []
    auditEvents.value = []
    await devicesStore.fetchDevices()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '下课失败')
  } finally {
    closing.value = false
  }
}

async function handleUnbind(studentId: string, studentName: string) {
  if (!activeSession.value) return
  try {
    await unbindStudent(activeSession.value.id, studentId, '教师手动解绑')
    ElMessage.success(`已解绑 ${studentName || studentId}`)
    await loadDetail(activeSession.value.id)
    await devicesStore.fetchDevices()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '解绑失败')
  }
}

async function handleResend() {
  if (!activeSession.value) return
  resending.value = true
  try {
    const res = await resendCheckin(activeSession.value.id) as any
    ElMessage.success(`已重发签到指令到 ${res.target_count || 0} 台设备`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '重发失败')
  } finally {
    resending.value = false
  }
}

async function handleResendOne(deviceId: string) {
  if (!activeSession.value) return
  try {
    await resendCheckin(activeSession.value.id, [deviceId])
    ElMessage.success('已重发')
  } catch {
    ElMessage.error('重发失败')
  }
}

async function handleCancelForceAll() {
  if (!activeSession.value) return
  cancellingForce.value = true
  try {
    await cancelForceCheckin(activeSession.value.id, { cancel_all: true })
    ElMessage.success('已解除全课堂后续的强制全屏模式')
    await loadDetail(activeSession.value.id)
    await devicesStore.refreshCheckinSession()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
  } finally {
    cancellingForce.value = false
  }
}

async function handleCancelForceDevices(deviceIds: string[]) {
  if (!activeSession.value || !deviceIds.length) return
  try {
    await cancelForceCheckin(activeSession.value.id, { device_ids: deviceIds })
    ElMessage.success(deviceIds.length > 1 ? `已取消 ${deviceIds.length} 台设备的强制签到` : '已取消该机强制签到')
    await loadDetail(activeSession.value.id)
    await devicesStore.refreshCheckinSession()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
  }
}

function openCheckoutDialog() {
  const s = activeSession.value
  const mode = (s?.checkout_mode || startForm.value.checkout_mode || 'button') as CheckoutMode
  checkoutForm.value = {
    checkout_mode: mode,
    checkout_secret: String(s?.checkout_secret || startForm.value.checkout_secret || (mode === 'passcode' ? generateRandomDigits(4) : '')),
    checkout_force: Boolean(Number(s?.checkout_force || 0) || startForm.value.checkout_force),
  }
  showCheckoutDialog.value = true
}

async function submitStartCheckout() {
  if (!activeSession.value) return
  const cf = checkoutForm.value
  if (cf.checkout_mode === 'passcode' && !cf.checkout_secret.trim()) {
    ElMessage.warning('请输入签退口令')
    return
  }
  if (cf.checkout_mode === 'gesture' && cf.checkout_secret.split('-').filter(Boolean).length < 4) {
    ElMessage.warning('请绘制至少连接 4 个点的签退九宫格图案')
    return
  }
  startingCheckout.value = true
  try {
    const res = await startCheckout(activeSession.value.id, {
      checkout_mode: cf.checkout_mode,
      checkout_secret: cf.checkout_mode === 'passcode' || cf.checkout_mode === 'gesture' ? cf.checkout_secret.trim() : '',
      checkout_force: Boolean(cf.checkout_force),
    })
    ElMessage.success(`已发起签退，通知了 ${res.target_count || 0} 台已签到设备`)
    showCheckoutDialog.value = false
    await loadDetail(activeSession.value.id)
    await devicesStore.refreshCheckinSession()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '发起签退失败')
  } finally {
    startingCheckout.value = false
  }
}

async function handleCloseCheckout() {
  if (!activeSession.value) return
  closingCheckout.value = true
  try {
    await closeCheckout(activeSession.value.id)
    ElMessage.success('已结束签退窗口')
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '结束签退失败')
  } finally {
    closingCheckout.value = false
  }
}

async function handleResendCheckout(deviceIds: string[] = []) {
  if (!activeSession.value) return
  resendingCheckout.value = true
  try {
    const res = await resendCheckout(activeSession.value.id, deviceIds)
    ElMessage.success(`已重发签退弹窗到 ${res.target_count || 0} 台设备`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '重发签退失败')
  } finally {
    resendingCheckout.value = false
  }
}

async function handleProxyCheckout(studentIds: string[]) {
  if (!activeSession.value || !studentIds.length) return
  try {
    const res = await proxyCheckout(activeSession.value.id, studentIds)
    ElMessage.success(`已代签退 ${res.checked_out.length} 人`)
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '代签退失败')
  }
}

function openSecretDialog(tab?: 'checkin' | 'checkout') {
  editingSecret.value = false
  if (tab) {
    secretTab.value = tab
  } else if (hasCheckoutSecret.value && !hasCheckinSecret.value) {
    secretTab.value = 'checkout'
  } else {
    secretTab.value = 'checkin'
  }
  showSecretDialog.value = true
}

function beginEditSecret() {
  secretDraft.value = String(activeSession.value?.checkin_secret || '')
  editingSecret.value = true
}

async function submitSecretUpdate() {
  if (!activeSession.value) return
  const mode = activeCheckinMode.value
  const val = secretDraft.value.trim()
  if (mode === 'passcode' && !val) {
    ElMessage.warning('请输入新口令')
    return
  }
  if (mode === 'gesture' && val.split('-').filter(Boolean).length < 4) {
    ElMessage.warning('请绘制至少连接 4 个点的九宫格图案')
    return
  }
  savingSecret.value = true
  try {
    await updateCheckinSecret(activeSession.value.id, { checkin_mode: mode, checkin_secret: val })
    ElMessage.success('签到暗号已更新')
    editingSecret.value = false
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '更新失败')
  } finally {
    savingSecret.value = false
  }
}

async function copySecret(text: string) {
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.info(`口令：${text}`)
  }
}

async function handleExport() {
  if (!activeSession.value) return
  const s = activeSession.value
  try {
    await downloadSessionCsv(s.id, `${s.title || 'class_session'}_${s.id}.csv`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '导出失败')
  }
}

function handleEdit() {
  if (!activeSession.value) return
  editForm.value = {
    title: activeSession.value.title || '',
    class_names: classNamesOf(activeSession.value),
    started_at: activeSession.value.started_at || activeSession.value.created_at || '',
    expires_at: activeSession.value.expires_at || '',
  }
  showEditDialog.value = true
}

function disablePastDate(d: Date): boolean {
  // 只禁掉 23:59 都已过去的"日期"。同一日期内的具体时间靠服务端再校验。
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  return d.getTime() < today.getTime()
}

async function submitEdit() {
  if (!activeSession.value) return
  editing.value = true
  try {
    const payload: EditSessionRequest = {
      title: editForm.value.title,
      class_names: editForm.value.class_names,
      started_at: editForm.value.started_at || '',
      expires_at: editForm.value.expires_at || '',
    }
    await editSession(activeSession.value.id, payload)
    ElMessage.success('课堂信息已更新')
    showEditDialog.value = false
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存失败')
  } finally {
    editing.value = false
  }
}

async function onCheckinClassSuggestion(msg: any) {
  const sessionId = Number(msg?.session_id || 0)
  const suggested = String(msg?.suggested_class || '').trim()
  const boundCount = Number(msg?.bound_count || 0)
  if (!sessionId || !suggested) return
  // 仅对当前活跃课堂生效；已忽略过的不再提示
  if (!activeSession.value || activeSession.value.id !== sessionId) return
  if (dismissedSuggestionSessionIds.has(sessionId)) return
  // 若该班级已在本课班级（含并班）里，不提示
  const currentClasses = classNamesOf(activeSession.value)
  if (currentClasses.includes(suggested)) return
  if (suggestionPromptOpen) return
  suggestionPromptOpen = true
  try {
    const isMerge = currentClasses.length > 0
    await ElMessageBox.confirm(
      isMerge
        ? `已有 ${boundCount} 位学生签到且全部来自「${suggested}」，当前课堂班级为「${currentClasses.join('、')}」。是否把「${suggested}」并入本课班级？（原名册与已签到学生保留）`
        : `已有 ${boundCount} 位学生签到且全部来自「${suggested}」，当前课堂未设置该班级。是否将本次签到班级设为「${suggested}」？（已签到学生保留）`,
      '智能班级识别',
      {
        confirmButtonText: isMerge ? `并入「${suggested}」` : `设为「${suggested}」`,
        cancelButtonText: '忽略',
        type: 'info',
      },
    )
    try {
      await editSession(sessionId, { class_names: [...currentClasses, suggested] })
      ElMessage.success(isMerge ? `已把 ${suggested} 并入本课班级` : `已将本次签到班级设为 ${suggested}`)
      await loadDetail(sessionId)
    } catch (e: any) {
      ElMessage.error(e?.response?.data?.detail || '更新失败')
    }
  } catch {
    // 用户点了忽略 / ESC
    dismissedSuggestionSessionIds.add(sessionId)
  } finally {
    suggestionPromptOpen = false
  }
}

let unsubSuggestion: (() => void) | null = null
let unsubCheckinUpdate: (() => void) | null = null

async function handleMarkAttendance(studentId: string, status: RosterManualStatus) {
  if (!activeSession.value) return
  try {
    await markAttendance(activeSession.value.id, studentId, status)
    ElMessage.success('已更新')
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '标记失败')
  }
}

// 座位菜单「写备注」：上课中直接给名册学生记备注（不动考勤状态）
async function handleEditSeatNote(seat: BoardSeat) {
  if (!activeSession.value || seat.mode !== 'roster' || !seat.studentId) return
  const current = String((seat.raw as RosterEntry)?.note || '')
  let value = ''
  try {
    const r = await ElMessageBox.prompt(
      `编辑「${seat.name}」的备注（清空保存即删除）：`,
      '编辑备注',
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: current,
        inputPlaceholder: '如：病假、参加竞赛、家长已请假…',
        inputPattern: /^[\s\S]{0,200}$/,
        inputErrorMessage: '备注最长 200 字',
      },
    )
    value = (r.value || '').trim()
  } catch {
    return // 用户取消
  }
  if (value === current) return
  try {
    await setAttendanceNote(activeSession.value.id, seat.studentId, value)
    ElMessage.success(value ? '备注已保存' : '备注已清除')
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存备注失败')
  }
}

// ── 补课标记 ──
const makeupPicker = reactive({ visible: false, studentId: '', studentName: '' })

function openMakeupPicker(row: RosterEntry) {
  makeupPicker.studentId = row.student_id
  makeupPicker.studentName = row.student_name
  makeupPicker.visible = true
}

async function handleUnmarkMakeup(studentId: string) {
  if (!activeSession.value) return
  try {
    await unmarkMakeup(activeSession.value.id, studentId)
    ElMessage.success('已取消补课标记')
    await loadDetail(activeSession.value.id)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '取消失败')
  }
}

// Lifecycle
onMounted(async () => {
  void fetchServerCheckinPrefs().then((serverPrefs) => {
    if (serverPrefs) applyCachedPrefs(serverPrefs)
  })
  await devicesStore.fetchDevices()
  await loadActive()
  await loadClassList()
  const ws = useAdminWebSocketStore()
  unsubSuggestion = ws.subscribe('checkin_class_suggestion', onCheckinClassSuggestion)
  unsubCheckinUpdate = ws.subscribe('checkin_update', () => {
    if (activeSession.value) {
      void loadDetail(activeSession.value.id)
    }
  })
  // 轮询签到状态
  pollTimer = setInterval(async () => {
    if (activeSession.value) {
      await loadDetail(activeSession.value.id)
      await devicesStore.fetchDevices()
    }
  }, 5000)
})

onBeforeUnmount(() => {
  if (previewDebounce) {
    clearTimeout(previewDebounce)
    previewDebounce = null
  }
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (unsubSuggestion) {
    unsubSuggestion()
    unsubSuggestion = null
  }
  if (unsubCheckinUpdate) {
    unsubCheckinUpdate()
    unsubCheckinUpdate = null
  }
})
</script>

<style scoped lang="scss">
.class-session-page {
  padding: 0;
}

.card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.session-title-area {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  min-width: 0;
}

.session-title {
  font-size: 18px;
  font-weight: bold;
  word-break: break-word;
}

.session-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.mobile-detail-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.stack-actions-card {
  flex-wrap: wrap;

  :deep(.mobile-card-actions) {
    width: 100%;
    padding-top: 8px;
    margin-top: 4px;
    border-top: 1px solid var(--line-soft);
    justify-content: flex-end;
    gap: 8px;
  }
}

.audit-detail-text {
  word-break: break-word;
}

.stats-row {
  display: flex;
  gap: 24px;
  margin: 8px 0;
}

.stat-item {
  display: flex;
  flex-direction: column;
  align-items: center;

  .stat-value {
    font-size: 28px;
    font-weight: bold;
    color: var(--el-text-color-primary);
  }

  .stat-label {
    font-size: 12px;
    color: var(--el-text-color-secondary);
    margin-top: 2px;
  }

  &.success .stat-value { color: var(--el-color-success); }
  &.warning .stat-value { color: var(--el-color-warning); }
  &.danger .stat-value { color: var(--el-color-danger); }
}

.session-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 20px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
  margin-top: 8px;
}

.emergency-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;

  code {
    padding: 1px 6px;
    border-radius: 4px;
    background: var(--el-fill-color);
    color: var(--el-text-color-primary);
    font-size: 12px;
  }
}

.checkout-strip {
  margin-top: 12px;
  padding: 10px 14px;
  border-radius: 10px;
  border: 1px solid var(--el-border-color-lighter);
  background: var(--el-fill-color-lighter);
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;

  &.state-open {
    border-color: color-mix(in srgb, var(--el-color-primary) 42%, transparent);
    background: color-mix(in srgb, var(--el-color-primary) 8%, transparent);
  }
}

.checkout-strip-info {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.checkout-strip-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.strip-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--el-text-color-placeholder);

  &.active {
    background: var(--el-color-success);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--el-color-success) 24%, transparent);
  }
}

.strip-stat {
  font-variant-numeric: tabular-nums;
}

.dialog-scroll-body {
  max-height: 68vh;
  overflow-y: auto;
  padding-right: 4px;
}

.form-group-card {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--el-border-color-lighter);
  background: var(--el-fill-color-lighter);
  margin-bottom: 12px;

  &:last-child {
    margin-bottom: 0;
  }
}

.group-title {
  font-size: 12px;
  font-weight: 700;
  color: var(--el-text-color-secondary);
  margin-bottom: 10px;
  letter-spacing: 0.02em;
}

.sub-hint {
  font-size: 12px;
  line-height: 1.4;
  margin-top: 4px;
}

.device-quick-bar {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 6px;
  align-items: center;
}

.mode-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;

  &.compact {
    gap: 6px;
  }
}

.mode-pill {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  padding: 9px 6px;
  border-radius: 9px;
  border: 1px solid var(--el-border-color);
  background: var(--el-bg-color);
  color: var(--el-text-color-primary);
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;

  &.compact {
    padding: 7px 6px;
  }

  &:hover {
    border-color: var(--el-color-primary);
  }

  &.active {
    border-color: var(--el-color-primary);
    background: color-mix(in srgb, var(--el-color-primary) 12%, transparent);
    color: var(--el-color-primary);
  }
}

.mode-pill-label {
  font-size: 13px;
  font-weight: 600;
}

.mode-pill-desc {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.mode-detail-box {
  margin-top: 10px;
}

.secret-input-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}

.secret-gen-btns {
  display: flex;
  gap: 6px;
  flex: none;
}

.center-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.rule-row {
  padding: 10px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);

  &:first-of-type {
    padding-top: 2px;
  }

  &.last {
    border-bottom: none;
    padding-bottom: 2px;
  }
}

.rule-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.rule-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.rule-sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
}

.rule-body {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--el-border-color-lighter);
}

.inline-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.stack-controls {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.dialog-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  width: 100%;
}

.footer-btns {
  display: flex;
  gap: 8px;
  margin-left: auto;
}

.cache-badge {
  font-size: 12px;
}

.secret-stage {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 16px 12px;
  border-radius: 12px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-lighter);
}

.secret-kind-label {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  font-weight: 600;
}

.secret-big-code {
  font-size: clamp(28px, 7vw, 44px);
  font-weight: 800;
  letter-spacing: 0.16em;
  color: var(--el-color-primary);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  word-break: break-all;
  text-align: center;
}

.secret-seq-pill {
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--el-fill-color);
  color: var(--el-text-color-primary);
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.secret-edit-box {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--el-border-color-lighter);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.secret-edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.muted {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

@media (max-width: 900px) {
  .stats-row {
    gap: 12px;
  }

  .stat-item .stat-value {
    font-size: 22px;
  }

  .session-meta {
    flex-wrap: wrap;
    gap: 8px 14px;
  }

  .session-actions {
    width: 100%;
    flex-wrap: wrap;
  }

  .checkout-strip {
    flex-direction: column;
    align-items: flex-start;
  }

  .checkout-strip-actions {
    width: 100%;
    justify-content: flex-end;
  }
}

@media (max-width: 560px) {
  .mode-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .secret-input-row {
    flex-direction: column;
    align-items: stretch;
  }

  .secret-gen-btns {
    justify-content: flex-end;
  }
}
</style>
