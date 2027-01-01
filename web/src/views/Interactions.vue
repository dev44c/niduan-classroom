<template>
  <div class="interactions">
    <CheckinBanner />
    <TargetSelectorBar
      :model-group-ids="groupIds"
      :model-device-ids="deviceIds"
      :mode="targetMode"
      :auto-kind="autoSelectionKind"
      :checkin-count="checkinCount"
      :online-count="onlineCountForBar"
      :loading="targetLoading"
      :history-count="sessions.length"
      :show-new-activity="!!currentDetail"
      @update:groupIds="onTargetUpdateGroupIds"
      @update:deviceIds="onTargetUpdateDeviceIds"
      @reset-auto="resetTargetAuto"
      @refresh="refreshTargets"
      @show-history="onOpenHistory"
      @new-activity="openLaunch()"
    />

    <!-- ① 无活动：扁平启动器卡片网格 + 最近活动速继 -->
    <div v-if="!currentDetail" class="launcher-area">
      <div class="launcher-head">
        <h2 class="launcher-title">发起课堂互动</h2>
        <span class="launcher-sub muted">选择活动进入专属工作台，或直接复用上次常用设置</span>
      </div>
      <div class="launcher-grid">
        <ActivityCard
          v-for="c in activityCards"
          :key="c.type"
          :type="c.type"
          :name="c.name"
          :description="c.description"
          :last-summary="c.lastSummary"
          :quick-action-label="c.quickActionLabel"
          @click="openLaunch(c.type)"
          @quick-launch="quickLaunchCard(c.type)"
        />
      </div>

      <div v-if="recentSessionsPreview.length" class="recent-strip">
        <div class="recent-strip-head">
          <span class="recent-strip-title">最近活动</span>
          <el-button link type="primary" size="small" @click="onOpenHistory">
            查看全部（{{ sessions.length }}）
          </el-button>
        </div>
        <div class="recent-strip-grid">
          <div
            v-for="s in recentSessionsPreview"
            :key="`rec-${s.id}`"
            class="recent-item"
            @click="openSessionFromHistory(s)"
          >
            <div class="recent-item-icon">
              <el-icon :size="16"><component :is="typeIconComponent(s.type)" /></el-icon>
            </div>
            <div class="recent-item-body">
              <div class="recent-item-title" :title="s.title || s.question">
                {{ s.title || s.question || typeLabel(s.type) }}
              </div>
              <div class="recent-item-meta muted">
                <span>{{ typeLabel(s.type) }}</span>
                <span v-if="s.status === 'active'" class="recent-live-dot">· 进行中</span>
                <span v-if="s.created_at">· {{ s.created_at.slice(5, 16) }}</span>
              </div>
            </div>
            <el-button
              v-if="canRelaunch(s.type)"
              size="small"
              :icon="RefreshRight"
              title="再次发起"
              @click.stop="relaunchFromList(s)"
            />
          </div>
        </div>
      </div>
    </div>

    <!-- 发起表单 Drawer（扁平分区 + 固定底部主按钮） -->
    <el-drawer
      v-model="launchDrawerVisible"
      direction="rtl"
      :size="isMobile ? '100%' : 560"
      :destroy-on-close="false"
      class="interaction-drawer"
    >
      <template #header>
        <div class="drawer-hd">
          <div class="drawer-hd-icon">
            <el-icon :size="18"><component :is="activeTabIcon" /></el-icon>
          </div>
          <div class="drawer-hd-text">
            <div class="drawer-hd-title">{{ launchDrawerTitle }}</div>
            <div class="drawer-hd-sub muted">{{ drawerTargetSummary }}</div>
          </div>
        </div>
      </template>

      <!-- 顶部 5 类活动扁平图标切换条 -->
      <div class="drawer-type-tabs" role="tablist">
        <button
          v-for="tab in drawerTabItems"
          :key="tab.value"
          type="button"
          role="tab"
          class="drawer-type-tab"
          :class="{ 'is-active': activeTab === tab.value }"
          :aria-selected="activeTab === tab.value"
          @click="activeTab = tab.value"
        >
          <el-icon :size="15"><component :is="tab.icon" /></el-icon>
          <span>{{ tab.label }}</span>
        </button>
      </div>

      <!-- 1. 点名 -->
      <el-form v-if="activeTab === 'rollcall'" label-position="top" class="drawer-form">
        <div class="drawer-section">
          <div class="drawer-section-title">点名设置</div>
          <el-form-item label="标题（可选）">
            <el-input v-model="rollcallTitle" placeholder="例如：第1节课点名" maxlength="100" show-word-limit />
          </el-form-item>
          <el-form-item label="签到限时" class="no-mb">
            <div class="duration-presets">
              <el-radio-group v-model="rollcallDurationPreset" @change="onRollcallDurationPreset">
                <el-radio-button :value="30">30s</el-radio-button>
                <el-radio-button :value="60">60s</el-radio-button>
                <el-radio-button :value="120">2 分钟</el-radio-button>
                <el-radio-button :value="0">自定义</el-radio-button>
              </el-radio-group>
              <el-input-number
                v-show="rollcallDurationPreset === 0"
                v-model="rollcallDuration"
                :min="5"
                :max="600"
              />
            </div>
          </el-form-item>
        </div>
      </el-form>

      <!-- 2. 抢答 -->
      <el-form v-else-if="activeTab === 'quick_answer'" label-position="top" class="drawer-form">
        <div class="drawer-section">
          <div class="drawer-section-title">抢答设置</div>
          <el-form-item label="题目 / 提示（可选）">
            <div class="form-row-with-action">
              <el-input v-model="quickQuestion" placeholder="例如：第3题，准备抢答" maxlength="200" show-word-limit />
              <el-dropdown
                v-if="recentQuickAnswerQuestions.length > 0"
                trigger="click"
                @command="(q: string) => (quickQuestion = q)"
              >
                <el-button size="default" :icon="Clock">
                  历史题目
                  <el-icon class="el-icon--right"><ArrowDown /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item
                      v-for="q in recentQuickAnswerQuestions"
                      :key="q"
                      :command="q"
                    >{{ q }}</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </el-form-item>
          <el-form-item label="抢答限时" class="no-mb">
            <div class="duration-presets">
              <el-radio-group v-model="quickDurationPreset" @change="onQuickDurationPreset">
                <el-radio-button :value="15">15s</el-radio-button>
                <el-radio-button :value="30">30s</el-radio-button>
                <el-radio-button :value="60">60s</el-radio-button>
                <el-radio-button :value="0">自定义</el-radio-button>
              </el-radio-group>
              <el-input-number
                v-show="quickDurationPreset === 0"
                v-model="quickDuration"
                :min="5"
                :max="300"
              />
            </div>
          </el-form-item>
        </div>
      </el-form>

      <!-- 3. 投票 -->
      <el-form v-else-if="activeTab === 'poll'" label-position="top" class="drawer-form">
        <div class="drawer-section">
          <div class="drawer-section-title">投票问题与快捷模板</div>
          <div class="poll-templates">
            <el-button
              v-for="tpl in pollTemplates"
              :key="tpl.name"
              size="small"
              @click="applyPollTemplate(tpl)"
            >{{ tpl.name }}</el-button>
          </div>
          <el-form-item label="问题" class="no-mb">
            <el-input v-model="pollQuestion" placeholder="例如：本节课节奏如何？" maxlength="200" show-word-limit />
          </el-form-item>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-head">
            <span class="drawer-section-title">选项（{{ pollOptions.length }} / 8）</span>
            <el-button size="small" :icon="Plus" :disabled="pollOptions.length >= 8" @click="addPollOption">新增选项</el-button>
          </div>
          <div class="poll-options">
            <div v-for="(_opt, idx) in pollOptions" :key="`po-${idx}`" class="poll-option-row">
              <span class="poll-opt-letter">{{ letterOf(idx) }}</span>
              <el-input v-model="pollOptions[idx]" placeholder="选项内容" maxlength="60" />
              <el-button
                size="small"
                :icon="ArrowUp"
                :disabled="idx === 0"
                title="上移"
                @click="movePollOption(idx, -1)"
              />
              <el-button
                size="small"
                :icon="ArrowDown"
                :disabled="idx === pollOptions.length - 1"
                title="下移"
                @click="movePollOption(idx, 1)"
              />
              <el-button
                size="small"
                type="danger"
                plain
                :icon="Delete"
                :disabled="pollOptions.length <= 2"
                title="删除"
                @click="removePollOption(idx)"
              />
            </div>
          </div>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-title">投票时长</div>
          <div class="duration-presets">
            <el-radio-group v-model="pollDurationPreset" @change="onPollDurationPreset">
              <el-radio-button :value="60">1 分钟</el-radio-button>
              <el-radio-button :value="120">2 分钟</el-radio-button>
              <el-radio-button :value="300">5 分钟</el-radio-button>
              <el-radio-button :value="0">自定义</el-radio-button>
            </el-radio-group>
            <el-input-number
              v-show="pollDurationPreset === 0"
              v-model="pollDuration"
              :min="10"
              :max="1800"
            />
          </div>
        </div>
      </el-form>

      <!-- 4. 随机选人 -->
      <el-form v-else-if="activeTab === 'random_pick'" label-position="top" class="drawer-form">
        <div class="drawer-section">
          <div class="drawer-section-title">基础与抽选范围</div>
          <el-form-item label="活动标题（可选）">
            <el-input v-model="randomPickTitle" placeholder="例如：回答问题" maxlength="100" show-word-limit />
          </el-form-item>
          <el-form-item label="抽取范围">
            <el-radio-group v-model="randomPickPoolMode">
              <el-radio-button value="devices">设备池（在线/签到）</el-radio-button>
              <el-radio-button value="roster">班级名册（无需设备）</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="randomPickPoolMode === 'roster'" label="抽取班级（可多选）">
            <el-select v-model="rosterClassNames" multiple filterable placeholder="选择要抽取的班级" style="width: 100%">
              <el-option v-for="c in rosterClassOptions" :key="c" :label="c" :value="c" />
            </el-select>
            <div class="pick-anim-switch-hint muted">学生未签到/无设备也能抽；同一轮内不重复，重名自动显示学号。</div>
          </el-form-item>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-title">抽选方式与动画</div>
          <el-form-item v-if="randomPickPoolMode === 'devices'" label="选人模式">
            <el-radio-group v-model="randomPickMode">
              <el-radio-button value="random">随机抽取</el-radio-button>
              <el-radio-button value="designated">指定选人</el-radio-button>
            </el-radio-group>
            <div v-if="randomPickMode === 'designated'" class="pick-anim-switch-hint muted">
              学生端依然看到随机滚动动画，最终精准停在您指定的学生上。
            </div>
          </el-form-item>

          <el-form-item v-if="randomPickPoolMode === 'devices' && randomPickMode === 'designated'" label="指定学生（可多选）">
            <el-select
              v-model="designatedDeviceIds"
              multiple
              filterable
              clearable
              placeholder="选择要指定的在线学生"
              style="width: 100%"
            >
              <DeviceOptions :devices="onlineDevices">
                <template #default="{ device }">
                  <el-option
                    :label="deviceDisplayName(device)"
                    :value="device.id"
                  />
                </template>
              </DeviceOptions>
            </el-select>
          </el-form-item>

          <el-form-item v-if="randomPickPoolMode === 'roster' || randomPickMode === 'random'" label="每次抽取人数">
            <el-radio-group v-model="randomPickCount">
              <el-radio-button v-for="n in 5" :key="`dpc-${n}`" :value="n">{{ n }} 人</el-radio-button>
            </el-radio-group>
          </el-form-item>

          <el-form-item label="抽取动画" class="no-mb">
            <div class="drawer-switch-row">
              <el-switch v-model="randomPickPlayAnim" active-text="播放动画" inactive-text="直接揭晓" />
              <span class="muted">关闭后教师端与学生端同步直接出结果</span>
            </div>
          </el-form-item>
        </div>
      </el-form>

      <!-- 5. 随堂小测 -->
      <el-form v-else-if="activeTab === 'quick_quiz'" label-position="top" class="drawer-form">
        <div class="drawer-quick-bar">
          <span class="muted">快速出题：</span>
          <el-button size="small" :icon="Clock" @click="openQuizHistory">复用历史小测</el-button>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-title">题目信息</div>
          <el-form-item label="标题（可选）">
            <el-input v-model="quizTitle" placeholder="例如：第3章随堂小测" maxlength="100" show-word-limit />
          </el-form-item>
          <el-form-item label="题型">
            <el-radio-group v-model="quizType" @change="onQuizTypeChange">
              <el-radio-button value="single">单选题</el-radio-button>
              <el-radio-button value="multiple">多选题</el-radio-button>
              <el-radio-button value="judge">判断题</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="题干" class="no-mb">
            <el-input
              v-model="quizStem"
              type="textarea"
              :rows="3"
              placeholder="请输入题目内容"
              maxlength="1000"
              show-word-limit
            />
          </el-form-item>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-head">
            <span class="drawer-section-title">选项与正确答案</span>
            <el-button
              v-if="quizType !== 'judge'"
              size="small"
              :icon="Plus"
              :disabled="quizOptions.length >= 6"
              @click="addOption"
            >新增选项</el-button>
          </div>
          <div class="quiz-options">
            <div v-for="(_opt, idx) in quizOptions" :key="`opt-${idx}`" class="quiz-option-row">
              <div class="quiz-option-head">
                <span class="quiz-letter" :class="{ 'is-correct': quizCorrect.includes(idx) }">{{ letterOf(idx) }}</span>
                <el-checkbox
                  :model-value="quizCorrect.includes(idx)"
                  @update:model-value="(v: unknown) => toggleCorrect(idx, !!v)"
                >
                  正确答案
                </el-checkbox>
                <el-button
                  v-if="quizType !== 'judge'"
                  size="small"
                  type="danger"
                  link
                  :icon="Delete"
                  :disabled="quizOptions.length <= 2"
                  style="margin-left: auto"
                  @click="removeOption(idx)"
                >
                  删除
                </el-button>
              </div>
              <el-input
                v-model="quizOptions[idx].text"
                :placeholder="`选项 ${letterOf(idx)} 文本`"
                maxlength="300"
                :disabled="quizType === 'judge'"
              />
            </div>
          </div>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-title">解析与时长</div>
          <el-form-item label="解析（可选，公布时展示给学生）">
            <el-input
              v-model="quizAnalysis"
              type="textarea"
              :rows="2"
              placeholder="例如：本题考查..."
              maxlength="1000"
            />
          </el-form-item>
          <el-form-item label="作答限时" class="no-mb">
            <div class="duration-presets">
              <el-radio-group v-model="quizDurationPreset" @change="onQuizDurationPreset">
                <el-radio-button :value="60">1 分钟</el-radio-button>
                <el-radio-button :value="120">2 分钟</el-radio-button>
                <el-radio-button :value="300">5 分钟</el-radio-button>
                <el-radio-button :value="0">自定义</el-radio-button>
              </el-radio-group>
              <el-input-number
                v-show="quizDurationPreset === 0"
                v-model="quizDuration"
                :min="10"
                :max="1800"
              />
            </div>
          </el-form-item>
        </div>
      </el-form>

      <!-- 6. 数字炸弹 -->
      <el-form v-else-if="activeTab === 'number_bomb'" label-position="top" class="drawer-form">
        <div class="drawer-section">
          <div class="drawer-section-title">主题与数字范围</div>
          <el-form-item label="任务 / 主题提示（可选）">
            <el-input v-model="bombTitle" placeholder="例如：中雷同学回答第 3 题" maxlength="100" show-word-limit />
          </el-form-item>
          <el-form-item label="快捷范围">
            <el-radio-group v-model="bombRangePreset" @change="onBombRangePreset">
              <el-radio-button value="1-50">1 ~ 50</el-radio-button>
              <el-radio-button value="1-100">1 ~ 100</el-radio-button>
              <el-radio-button value="1-200">1 ~ 200</el-radio-button>
              <el-radio-button value="custom">自定义</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <div class="nb-form-row">
            <el-form-item label="最小值">
              <el-input-number v-model="bombMinVal" :min="0" :max="9997" @change="bombRangePreset = 'custom'" />
            </el-form-item>
            <el-form-item label="最大值">
              <el-input-number v-model="bombMaxVal" :min="2" :max="9999" @change="bombRangePreset = 'custom'" />
            </el-form-item>
          </div>
        </div>

        <div class="drawer-section">
          <div class="drawer-section-title">炸弹设置与节奏</div>
          <el-form-item label="炸弹数字设置">
            <el-radio-group v-model="bombMode">
              <el-radio-button value="random">系统随机</el-radio-button>
              <el-radio-button value="manual">老师指定</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="bombMode === 'manual'" label="指定炸弹数字（防投屏遮罩）">
            <el-input
              v-model="bombManualInput"
              type="password"
              show-password
              placeholder="输入范围内的整数"
              maxlength="4"
            />
          </el-form-item>
          <el-form-item label="每次屏幕候选数">
            <el-radio-group v-model="bombChoicesCount">
              <el-radio-button :value="4">4 个</el-radio-button>
              <el-radio-button :value="6">6 个</el-radio-button>
              <el-radio-button :value="8">8 个</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="单步倒计时（超时或离线将自动随机替选）">
            <el-radio-group v-model="bombTurnTimeoutSec">
              <el-radio-button :value="8">8 秒</el-radio-button>
              <el-radio-button :value="12">12 秒</el-radio-button>
              <el-radio-button :value="15">15 秒</el-radio-button>
              <el-radio-button :value="20">20 秒</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="特别效果与音效" class="no-mb">
            <div class="drawer-switch-row">
              <el-switch v-model="bombEnableEffects" active-text="开启预警与音效" inactive-text="静默模式" />
            </div>
          </el-form-item>
        </div>
      </el-form>

      <template #footer>
        <div class="drawer-foot">
          <div class="drawer-foot-info muted">
            <template v-if="activeTab === 'random_pick' && pickRoundInfo">
              第 {{ pickRoundInfo.round_no }} 轮 · 已抽 {{ pickRoundInfo.picked_count }} / {{ pickRoundInfo.pool_count }} 人
            </template>
            <template v-else>
              {{ drawerTargetSummary }}
            </template>
          </div>
          <div class="drawer-foot-actions">
            <el-button size="default" @click="launchDrawerVisible = false">取消</el-button>
            <el-button
              type="primary"
              size="large"
              :icon="activeTabIcon"
              :loading="drawerSubmitting"
              @click="submitActiveTab"
            >
              {{ activeTabSubmitLabel }}
            </el-button>
          </div>
        </div>
      </template>
    </el-drawer>

    <!-- ② 有活动：扁平专属工作台 -->
    <UiCard v-if="currentDetail" class="result-card">
      <template #header>
        <div class="stage-head">
          <div class="stage-head-left">
            <el-tooltip content="返回互动大厅" placement="top">
              <el-button
                class="stage-back-btn"
                size="default"
                :icon="ArrowLeft"
                @click="backToLauncher"
              />
            </el-tooltip>
            <div class="stage-type-icon">
              <el-icon :size="20"><component :is="currentTypeIcon" /></el-icon>
            </div>
            <div class="stage-title-block">
              <div class="stage-meta-row">
                <span class="stage-type-name">{{ currentTypeName }}</span>
                <el-tag
                  v-if="currentDetail.session.type !== 'random_pick'"
                  :type="currentDetail.session.status === 'active' ? 'success' : 'info'"
                  size="small"
                  effect="light"
                >{{ currentDetail.session.status === 'active' ? '进行中' : '已结束' }}</el-tag>
                <el-tag
                  v-if="currentDetail.session.type === 'quick_quiz'"
                  type="info"
                  size="small"
                  effect="plain"
                >{{ quizTypeLabel }}</el-tag>
                <el-tag
                  v-if="currentDetail.session.type === 'quick_quiz' && currentQuizExtras?.results_revealed"
                  type="success"
                  size="small"
                  effect="plain"
                >已公布</el-tag>
                <el-tag
                  v-if="currentDetail.session.type === 'random_pick'"
                  type="info"
                  size="small"
                  effect="plain"
                >{{ isRosterSession ? '班级名册' : '设备池' }}</el-tag>
                <span class="result-head-id muted">#{{ currentDetail.session.id }}</span>
              </div>
              <div class="stage-title" :title="currentDetail.session.title || currentDetail.session.question">
                {{ currentDetail.session.title || currentDetail.session.question || currentTypeName }}
              </div>
            </div>
          </div>

          <!-- 清晰分组的操作区：刷新 | 活动主循环 CTA（带图标，大尺寸） -->
          <div class="stage-actions">
            <el-tooltip content="刷新当前数据" placement="top">
              <el-button
                size="default"
                :icon="Refresh"
                :loading="currentLoading"
                @click="refreshCurrent"
              />
            </el-tooltip>

            <span class="stage-action-sep" />

            <!-- 抢答主操作 -->
            <template v-if="currentDetail.session.type === 'quick_answer'">
              <template v-if="currentDetail.session.status === 'active'">
                <el-button
                  size="large"
                  type="warning"
                  plain
                  :icon="CircleClose"
                  :loading="closingCurrent"
                  @click="closeCurrent"
                >结束抢答</el-button>
                <el-button
                  size="default"
                  :icon="RefreshRight"
                  :loading="startingQuick"
                  @click="relaunchCurrent"
                >重开一题</el-button>
              </template>
              <template v-else>
                <el-button
                  size="large"
                  type="primary"
                  :icon="RefreshRight"
                  :loading="startingQuick"
                  @click="relaunchCurrent"
                >再来一题</el-button>
                <el-button
                  size="default"
                  :icon="EditPen"
                  @click="openEditAndRelaunch"
                >改题再发</el-button>
              </template>
            </template>

            <!-- 随机选人头部操作（主 CTA 位于舞台中心紧贴选中结果） -->
            <template v-else-if="currentDetail.session.type === 'random_pick'">
              <el-button
                size="default"
                :icon="Setting"
                @click="openLaunch('random_pick')"
              >抽选设置</el-button>
            </template>

            <!-- 投票主操作 -->
            <template v-else-if="currentDetail.session.type === 'poll'">
              <template v-if="currentDetail.session.status === 'active'">
                <el-button
                  size="large"
                  type="warning"
                  plain
                  :icon="CircleClose"
                  :loading="closingCurrent"
                  @click="closeCurrent"
                >结束投票</el-button>
                <el-button
                  size="default"
                  :icon="RefreshRight"
                  @click="relaunchCurrent"
                >再次发起</el-button>
              </template>
              <template v-else>
                <el-button
                  v-if="canShowPollResults"
                  size="large"
                  type="primary"
                  :icon="Monitor"
                  :loading="showingPollResults"
                  @click="doShowPollResults"
                >展示给学生</el-button>
                <el-button
                  size="default"
                  :icon="RefreshRight"
                  @click="relaunchCurrent"
                >再次发起</el-button>
              </template>
            </template>

            <!-- 随堂小测主操作 -->
            <template v-else-if="currentDetail.session.type === 'quick_quiz'">
              <el-button
                v-if="currentDetail.session.status === 'active'"
                size="default"
                type="warning"
                plain
                :icon="CircleClose"
                :loading="closingCurrent"
                @click="closeCurrent"
              >结束作答</el-button>
              <el-button
                v-if="canShowQuizResults"
                size="large"
                type="primary"
                :icon="Promotion"
                :loading="showingQuizResults"
                @click="doShowQuizResults"
              >{{ currentQuizExtras?.results_revealed ? '重新公布结果' : '公布答案与解析' }}</el-button>
              <el-dropdown trigger="click" @command="onQuizRelaunchCmd">
                <el-button size="default" :icon="RefreshRight">
                  再测一题
                  <el-icon class="el-icon--right"><ArrowDown /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="new">新建题目发起</el-dropdown-item>
                    <el-dropdown-item command="history">复用历史小测</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </template>

            <!-- 点名主操作 -->
            <template v-else-if="currentDetail.session.type === 'rollcall'">
              <el-button
                v-if="currentDetail.session.status === 'active'"
                size="large"
                type="warning"
                plain
                :icon="CircleClose"
                :loading="closingCurrent"
                @click="closeCurrent"
              >结束点名</el-button>
              <el-button
                v-else
                size="large"
                type="primary"
                :icon="RefreshRight"
                :loading="startingRollcall"
                @click="relaunchCurrent"
              >再次点名</el-button>
              <el-button
                size="default"
                :icon="Download"
                @click="exportRollcallCSV"
              >导出</el-button>
            </template>

            <!-- 数字炸弹主操作 -->
            <template v-else-if="currentDetail.session.type === 'number_bomb'">
              <el-button
                v-if="currentDetail.session.status === 'active'"
                size="large"
                type="warning"
                plain
                :icon="CircleClose"
                :loading="closingCurrent"
                @click="closeCurrent"
              >结束游戏</el-button>
              <template v-else>
                <el-button
                  size="large"
                  type="primary"
                  :icon="RefreshRight"
                  :loading="startingNumberBomb"
                  @click="relaunchCurrent"
                >再来一局</el-button>
                <el-button
                  size="default"
                  :icon="Setting"
                  @click="openEditAndRelaunch"
                >改设置再发</el-button>
              </template>
            </template>
          </div>
        </div>
      </template>

      <!-- ── 1. 点名：到课看板 + 缺勤置顶优先 ── -->
      <div v-if="currentDetail.session.type === 'rollcall'" class="stage-section">
        <InteractionProgressHeader :detail="currentDetail" response-label="已签到" />

        <div class="stat-trio">
          <div class="stat-tile">
            <div class="stat-tile-val is-good">{{ rollcallPresentCount }}</div>
            <div class="stat-tile-lab">已签到人数</div>
          </div>
          <div class="stat-tile">
            <div class="stat-tile-val" :class="{ 'is-bad': rollcallAbsentTargets.length > 0 }">
              {{ rollcallAbsentTargets.length }}
            </div>
            <div class="stat-tile-lab">未签到 / 缺勤</div>
          </div>
          <div class="stat-tile">
            <div class="stat-tile-val is-brand">{{ rollcallRate }}%</div>
            <div class="stat-tile-lab">当前到课率（共 {{ currentDetail.stats.target_count }} 人）</div>
          </div>
        </div>

        <!-- 缺勤优先提示区 -->
        <div v-if="rollcallAbsentTargets.length" class="absent-spotlight">
          <div class="absent-spot-head">
            <span>尚未签到（{{ rollcallAbsentTargets.length }} 人）</span>
            <span class="absent-spot-sub">优先核对未响应同学</span>
          </div>
          <div class="absent-spot-list">
            <span
              v-for="t in rollcallAbsentTargets"
              :key="`rc-abs-${t.id}`"
              class="absent-chip"
            >
              <span class="online-dot" :class="{ 'is-on': t.status === 'online' }" />
              <RespondentName
                :name="t.bound_student_name"
                :device-name="t.name"
                :device-id="t.id"
                :checked-in="!!t.bound_student_name"
                :show-checkin-tag="false"
              />
            </span>
          </div>
        </div>

        <div class="flat-panel">
          <div class="flat-panel-head">
            <el-segmented v-model="rollcallFilter" :options="rollcallFilterOptions" size="default" />
            <el-input
              v-model="rollcallSearch"
              size="default"
              clearable
              placeholder="搜索学生姓名或设备"
              class="panel-search"
            />
          </div>
          <div v-if="isMobile" class="mobile-list-scroll">
            <MobileListCard v-for="row in filteredRollcallTargets" :key="row.id">
              <template #title>
                <RespondentName
                  :name="row.bound_student_name"
                  :device-name="row.name"
                  :device-id="row.id"
                  :checked-in="!!row.bound_student_name"
                  :show-checkin-tag="false"
                />
              </template>
              <template #status>
                <el-tag :type="row.responded ? 'success' : 'danger'" size="small" effect="light">
                  {{ row.responded ? '已签到' : '未签到' }}
                </el-tag>
              </template>
              <template #meta>
                <span v-if="row.group_name">班级：{{ row.group_name }}</span>
                <span class="online-status">
                  <span class="online-dot" :class="{ 'is-on': row.status === 'online' }" />
                  {{ row.status === 'online' ? '在线' : '离线' }}
                </span>
              </template>
            </MobileListCard>
            <el-empty v-if="!filteredRollcallTargets.length" description="暂无名单" :image-size="60" />
          </div>
          <el-table v-else :data="filteredRollcallTargets" size="small" style="width: 100%" max-height="420">
            <el-table-column label="学生 / 设备" min-width="200">
              <template #default="{ row }">
                <RespondentName
                  :name="row.bound_student_name"
                  :device-name="row.name"
                  :device-id="row.id"
                  :checked-in="!!row.bound_student_name"
                  :show-checkin-tag="false"
                />
              </template>
            </el-table-column>
            <el-table-column prop="group_name" label="班级" width="140" />
            <el-table-column label="设备状态" width="100">
              <template #default="{ row }">
                <span class="online-status">
                  <span class="online-dot" :class="{ 'is-on': row.status === 'online' }" />
                  {{ row.status === 'online' ? '在线' : '离线' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="签到状态" width="100">
              <template #default="{ row }">
                <el-tag :type="row.responded ? 'success' : 'danger'" size="small" effect="light">
                  {{ row.responded ? '已签到' : '未签到' }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>

      <!-- ── 2. 抢答：竞技场 / 冠军领奖台 ── -->
      <QuickAnswerResultCard
        v-else-if="currentDetail.session.type === 'quick_answer'"
        :detail="currentDetail"
        :can-award="false"
        @relaunch="relaunchCurrent"
      />

      <!-- ── 3. 投票：图表 + 四维明细 ── -->
      <PollResultCard
        v-else-if="currentDetail.session.type === 'poll'"
        :detail="currentDetail"
        :showing-results="showingPollResults"
        :can-award="false"
        @show-results="doShowPollResults"
        @relaunch="relaunchCurrent"
      />

      <!-- ── 4. 随堂小测：题目讲评与学情驾驶舱 ── -->
      <div v-else-if="currentDetail.session.type === 'quick_quiz'" class="stage-section">
        <InteractionProgressHeader :detail="currentDetail" response-label="已作答" />

        <div class="quiz-layout">
          <!-- 左栏：题干 + 选项分布进度条 + 解析 -->
          <div class="flat-panel">
            <div class="flat-panel-head">
              <span class="flat-panel-title">题目与作答分布</span>
              <span class="muted">
                共 {{ currentDetail.stats.response_count }} 人交卷 · 悬停人数查看名单
              </span>
            </div>

            <div class="quiz-detail-stem">{{ currentQuizExtras?.stem || '-' }}</div>

            <div class="quiz-options-view">
              <div
                v-for="(opt, idx) in currentQuizExtras?.options || []"
                :key="`ropt-${idx}`"
                class="quiz-option-view"
                :class="{
                  'is-correct': (currentQuizExtras?.correct_answer || []).includes(idx),
                  'is-trap': idx === quizTrapOptionIdx,
                }"
              >
                <div class="quiz-option-head-view">
                  <span
                    class="quiz-letter"
                    :class="{
                      'is-correct': (currentQuizExtras?.correct_answer || []).includes(idx),
                      'is-trap': idx === quizTrapOptionIdx,
                    }"
                  >{{ letterOf(idx) }}</span>
                  <span class="quiz-opt-text">{{ opt.text || '（见图片）' }}</span>
                  <el-tag
                    v-if="(currentQuizExtras?.correct_answer || []).includes(idx)"
                    type="success"
                    size="small"
                    effect="light"
                  >正确答案</el-tag>
                  <el-tag
                    v-else-if="idx === quizTrapOptionIdx"
                    type="danger"
                    size="small"
                    effect="light"
                  >高频错项</el-tag>
                  <span
                    class="quiz-opt-count"
                    :title="quizVoterNamesLabel(idx)"
                  >
                    {{ (currentQuizStats.per_option_counts || [])[idx] || 0 }} 人
                    <span class="muted">({{ quizOptionPercent(idx) }}%)</span>
                  </span>
                </div>
                <UiProgressBar
                  :value="quizOptionPercent(idx)"
                  :tone="(currentQuizExtras?.correct_answer || []).includes(idx) ? 'good' : (idx === quizTrapOptionIdx ? 'bad' : 'muted')"
                  size="sm"
                />
              </div>
            </div>

            <div v-if="currentQuizExtras?.analysis" class="quiz-analysis">
              <span class="quiz-analysis-label">题目解析：</span>{{ currentQuizExtras.analysis }}
            </div>
          </div>

          <!-- 右栏：学情 KPI 三联 + 错题快筛名单 -->
          <div class="quiz-side">
            <div class="stat-trio">
              <div class="stat-tile">
                <div class="stat-tile-val is-good">{{ currentQuizStats.accuracy }}%</div>
                <div class="stat-tile-lab">正确率</div>
              </div>
              <div class="stat-tile">
                <div class="stat-tile-val">{{ currentDetail.stats.response_count }}<span class="stat-den">/{{ currentDetail.stats.target_count }}</span></div>
                <div class="stat-tile-lab">已作答</div>
              </div>
              <div class="stat-tile">
                <div class="stat-tile-val" :class="{ 'is-bad': quizWrongCount > 0 }">{{ quizWrongCount }}</div>
                <div class="stat-tile-lab">答错人数</div>
              </div>
            </div>

            <div class="flat-panel">
              <div class="flat-panel-head">
                <el-segmented v-model="quizFilter" :options="quizFilterOptions" size="default" />
              </div>
              <div v-if="isMobile" class="mobile-list-scroll">
                <MobileListCard v-for="row in filteredQuizTargets" :key="row.id">
                  <template #title>{{ deviceRowLabel(row) }}</template>
                  <template #status>
                    <el-tag
                      v-if="quizResponseByDevice[row.id]"
                      :type="quizResponseByDevice[row.id].is_correct ? 'success' : 'danger'"
                      size="small"
                      effect="light"
                    >
                      {{ quizResponseByDevice[row.id].is_correct ? '正确' : '错误' }}
                    </el-tag>
                    <el-tag v-else size="small" type="info" effect="plain">未交</el-tag>
                  </template>
                  <template #meta>
                    <span>作答：
                      <span v-if="quizResponseByDevice[row.id]" class="quiz-ans-val">
                        {{ quizResponseByDevice[row.id].selected?.map(letterOf).join('、') || '-' }}
                      </span>
                      <span v-else class="muted">未答</span>
                    </span>
                  </template>
                </MobileListCard>
                <el-empty v-if="!filteredQuizTargets.length" description="暂无名单" :image-size="60" />
              </div>
              <el-table v-else :data="filteredQuizTargets" size="small" style="width: 100%" max-height="420">
                <el-table-column label="学生 / 设备" min-width="150">
                  <template #default="{ row }">
                    {{ deviceRowLabel(row) }}
                  </template>
                </el-table-column>
                <el-table-column label="作答" width="84">
                  <template #default="{ row }">
                    <span v-if="quizResponseByDevice[row.id]" class="quiz-ans-val">
                      {{ quizResponseByDevice[row.id].selected?.map(letterOf).join('、') || '-' }}
                    </span>
                    <span v-else class="muted">未答</span>
                  </template>
                </el-table-column>
                <el-table-column label="结果" width="76">
                  <template #default="{ row }">
                    <el-tag
                      v-if="quizResponseByDevice[row.id]"
                      :type="quizResponseByDevice[row.id].is_correct ? 'success' : 'danger'"
                      size="small"
                      effect="light"
                    >
                      {{ quizResponseByDevice[row.id].is_correct ? '正确' : '错误' }}
                    </el-tag>
                    <el-tag v-else size="small" type="info" effect="plain">未交</el-tag>
                  </template>
                </el-table-column>
              </el-table>
            </div>
          </div>
        </div>
      </div>

      <!-- ── 4.5 数字炸弹：全班协同拆弹舞台 ── -->
      <NumberBombStage
        v-else-if="currentDetail.session.type === 'number_bomb'"
        :detail="currentDetail"
        :can-award="false"
        @relaunch="relaunchCurrent"
        @updated="(d) => { currentDetail = d; if (d.session.status !== 'active') stopAutoRefresh() }"
      />

      <!-- ── 5. 随机选人：抽签大舞台 + 进度池（零 el-descriptions 冗余） ── -->
      <div v-else-if="currentDetail.session.type === 'random_pick'" class="stage-section">
        <div class="pick-stage">
          <div class="pick-stage-meta">
            <span v-if="pickRoundInfo" class="pick-round-badge">
              第 {{ pickRoundInfo.round_no }} 轮 · 已抽 {{ pickRoundInfo.picked_count }} / {{ pickRoundInfo.pool_count }} 人
            </span>
            <el-tag v-if="randomPickPoolMode === 'devices' && randomPickMode === 'designated'" type="warning" size="small" effect="plain">指定模式</el-tag>
          </div>

          <div v-if="lastPickResult && lastPickResult.length" class="pick-winners-wrap">
            <div class="pick-winners-hint muted">本次选中结果</div>
            <div class="pick-hero-grid">
              <div
                v-for="p in lastPickResult"
                :key="p.id"
                class="pick-hero-card"
              >
                <span class="pick-avatar pick-avatar-lg" :style="pickAvatarStyle(p)">
                  <span class="pick-avatar-init">{{ pickInitial(p) }}</span>
                </span>
                <div class="pick-hero-name">{{ p.name }}</div>
              </div>
            </div>
          </div>
          <div v-else class="pick-empty muted">点击下方「继续抽取」开始本轮抽选</div>

          <!-- 紧贴舞台中央的快捷参数（含随机/指定切换）+ 主循环 CTA -->
          <div class="pick-dock">
            <div class="pick-dock-controls">
              <div v-if="!isRosterSession" class="pick-ctrl-item">
                <span class="pick-ctrl-label">选人模式</span>
                <el-radio-group v-model="randomPickMode" size="small">
                  <el-radio-button value="random">随机抽取</el-radio-button>
                  <el-radio-button value="designated">指定选人</el-radio-button>
                </el-radio-group>
              </div>
              <div v-if="isRosterSession || randomPickMode === 'random'" class="pick-ctrl-item">
                <span class="pick-ctrl-label">每次抽取</span>
                <el-radio-group v-model="randomPickCount" size="small">
                  <el-radio-button v-for="n in 5" :key="`pc-${n}`" :value="n">{{ n }}人</el-radio-button>
                </el-radio-group>
              </div>
              <div class="pick-ctrl-item">
                <span class="pick-ctrl-label">抽取动画</span>
                <el-switch v-model="randomPickPlayAnim" active-text="开启" inactive-text="直出" inline-prompt />
              </div>
            </div>

            <!-- 指定选人内联选择器（无需打开抽屉即可点选学生） -->
            <div v-if="!isRosterSession && randomPickMode === 'designated'" class="pick-designated-bar">
              <el-select
                v-model="designatedDeviceIds"
                multiple
                filterable
                clearable
                collapse-tags
                collapse-tags-tooltip
                :max-collapse-tags="3"
                placeholder="选择要指定的在线学生（也可直接点下方名单「设为指定」）"
                class="pick-designated-select"
              >
                <DeviceOptions :devices="onlineDevices">
                  <template #default="{ device }">
                    <el-option
                      :label="deviceDisplayName(device)"
                      :value="device.id"
                    />
                  </template>
                </DeviceOptions>
              </el-select>
              <span class="pick-designated-tip muted">学生端仍看到随机滚动动画</span>
            </div>

            <div class="pick-dock-cta">
              <el-button
                type="primary"
                size="large"
                class="pick-cta-btn"
                :icon="(!isRosterSession && randomPickMode === 'designated') ? Aim : RefreshRight"
                :loading="startingRandomPick"
                :disabled="!isRosterSession && randomPickMode === 'designated' && designatedDeviceIds.length === 0"
                @click="relaunchCurrent"
              >
                <template v-if="!isRosterSession && randomPickMode === 'designated'">
                  {{ designatedDeviceIds.length ? `按指定抽取（已选 ${designatedDeviceIds.length} 人）` : '请先选择指定学生' }}
                </template>
                <template v-else-if="pickRoundInfo && pickRoundInfo.picked_count >= pickRoundInfo.pool_count">
                  开启第 {{ pickRoundInfo.round_no + 1 }} 轮抽取
                </template>
                <template v-else>
                  继续抽取 {{ randomPickCount }} 人{{ pickRemainingCount !== null ? `（剩余 ${pickRemainingCount} 人）` : '' }}
                </template>
              </el-button>
            </div>
          </div>
        </div>

        <!-- 本轮抽取进度 + 候选池名单 -->
        <div class="flat-panel">
          <div v-if="pickRoundInfo" class="pick-round-bar">
            <div class="pick-round-bar-top">
              <span class="flat-panel-title">第 {{ pickRoundInfo.round_no }} 轮进度</span>
              <span class="muted">
                已抽 {{ pickRoundInfo.picked_count }} / {{ pickRoundInfo.pool_count }} 人（一轮内不重复，抽满自动开新一轮）
              </span>
            </div>
            <UiProgressBar :value="pickRoundPercent" tone="brand" size="sm" />
          </div>

          <div class="flat-panel-head">
            <el-segmented v-model="pickPoolFilter" :options="pickPoolFilterOptions" size="default" />
            <el-input
              v-model="pickSearch"
              size="default"
              clearable
              placeholder="搜索学生姓名…"
              class="panel-search"
            />
          </div>

          <div v-if="isMobile" class="mobile-list-scroll">
            <MobileListCard v-for="row in filteredPickTargets" :key="row.id">
              <template #title>
                <span class="pick-row-student">
                  <span class="pick-avatar pick-avatar-sm" :style="targetAvatarStyle(row)">
                    <span class="pick-avatar-init">{{ targetInitial(row) }}</span>
                  </span>
                  <span>{{ deviceRowLabel(row) }}</span>
                </span>
              </template>
              <template #status>
                <el-tag
                  v-if="lastPickResult?.some(p => p.id === row.id)"
                  type="primary"
                  size="small"
                  effect="light"
                >本次选中</el-tag>
              </template>
              <template v-if="!isRosterSession" #meta>
                <span v-if="row.group_name">班级：{{ row.group_name }}</span>
                <span class="online-status">
                  <span class="online-dot" :class="{ 'is-on': row.status === 'online' }" />
                  {{ row.status === 'online' ? '在线' : '离线' }}
                </span>
              </template>
              <template
                v-if="!isRosterSession && randomPickMode === 'designated'"
                #extra
              >
                <div class="pick-row-actions">
                  <el-button
                    size="small"
                    :type="designatedDeviceIds.includes(row.id) ? 'primary' : 'default'"
                    :plain="!designatedDeviceIds.includes(row.id)"
                    :disabled="row.status !== 'online'"
                    @click="toggleDesignatedDevice(row.id)"
                  >
                    {{ designatedDeviceIds.includes(row.id) ? '已指定' : '设为指定' }}
                  </el-button>
                </div>
              </template>
            </MobileListCard>
            <el-empty v-if="!filteredPickTargets.length" description="暂无名单" :image-size="60" />
          </div>
          <el-table v-else :data="filteredPickTargets" size="small" style="width: 100%" max-height="380">
            <el-table-column label="学生 / 设备" min-width="200">
              <template #default="{ row }">
                <span class="pick-row-student">
                  <span class="pick-avatar pick-avatar-sm" :style="targetAvatarStyle(row)">
                    <span class="pick-avatar-init">{{ targetInitial(row) }}</span>
                  </span>
                  <span>{{ deviceRowLabel(row) }}</span>
                </span>
              </template>
            </el-table-column>
            <el-table-column v-if="!isRosterSession" prop="group_name" label="班级" width="140" />
            <el-table-column v-if="!isRosterSession" label="在线状态" width="96">
              <template #default="{ row }">
                <span class="online-status">
                  <span class="online-dot" :class="{ 'is-on': row.status === 'online' }" />
                  {{ row.status === 'online' ? '在线' : '离线' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="本轮状态" width="100">
              <template #default="{ row }">
                <el-tag
                  v-if="lastPickResult?.some(p => p.id === row.id)"
                  type="primary"
                  size="small"
                  effect="light"
                >本次选中</el-tag>
                <span v-else class="muted">—</span>
              </template>
            </el-table-column>
            <el-table-column
              v-if="!isRosterSession && randomPickMode === 'designated'"
              label="操作"
              width="120"
              align="right"
            >
              <template #default="{ row }">
                <div class="pick-row-actions">
                  <el-button
                    size="small"
                    :type="designatedDeviceIds.includes(row.id) ? 'primary' : 'default'"
                    :plain="!designatedDeviceIds.includes(row.id)"
                    :disabled="row.status !== 'online'"
                    @click="toggleDesignatedDevice(row.id)"
                  >
                    {{ designatedDeviceIds.includes(row.id) ? '已指定' : '设为指定' }}
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>
    </UiCard>

    <!-- 历史 Drawer（扁平卡片列表 + 清晰筛选） -->
    <el-drawer
      v-model="historyDrawerVisible"
      direction="rtl"
      :size="isMobile ? '100%' : 680"
      class="interaction-drawer"
    >
      <template #header>
        <div class="drawer-hd">
          <div class="drawer-hd-icon">
            <el-icon :size="18"><Clock /></el-icon>
          </div>
          <div class="drawer-hd-text">
            <div class="drawer-hd-title">历史会话</div>
            <div class="drawer-hd-sub muted">共 {{ filteredSessions.length }} 条记录 · 点击任意一条查看详情</div>
          </div>
          <el-button
            size="small"
            :icon="Refresh"
            :loading="sessionsLoading"
            style="margin-left: auto"
            @click="loadSessions"
          >刷新</el-button>
        </div>
      </template>

      <div class="history-toolbar">
        <el-select
          v-model="historyTypeFilter"
          size="default"
          clearable
          placeholder="全部类型"
          class="history-filter-type"
        >
          <el-option
            v-for="t in historyTypeOptions"
            :key="t.value"
            :label="t.label"
            :value="t.value"
          />
        </el-select>
        <el-select
          v-model="historyClassFilter"
          size="default"
          clearable
          filterable
          placeholder="全部班级"
          class="history-filter-class"
        >
          <el-option
            v-for="c in historyClassOptions"
            :key="c"
            :label="c"
            :value="c"
          />
        </el-select>
        <el-input
          v-model="historyStudentFilter"
          size="default"
          clearable
          placeholder="按学生姓名筛选"
          class="history-filter-student"
        />
        <el-button
          v-if="historyTypeFilter || historyClassFilter || historyStudentFilter"
          size="small"
          link
          type="primary"
          @click="historyTypeFilter = ''; historyClassFilter = ''; historyStudentFilter = ''"
        >清空筛选</el-button>
      </div>

      <div v-loading="sessionsLoading" class="history-list">
        <div v-if="!pagedSessions.length" class="history-empty muted">暂无符合条件的历史会话</div>
        <div
          v-for="row in pagedSessions"
          :key="`hist-${row.id}`"
          class="history-item"
          @click="openSessionFromHistory(row)"
        >
          <div class="history-item-icon">
            <el-icon :size="17"><component :is="typeIconComponent(row.type)" /></el-icon>
          </div>
          <div class="history-item-body">
            <div class="history-item-top">
              <span class="history-item-title" :title="row.title || row.question">
                {{ row.title || row.question || typeLabel(row.type) }}
              </span>
              <el-tag
                :type="row.status === 'active' ? 'success' : 'info'"
                size="small"
                effect="light"
              >{{ row.status === 'active' ? '进行中' : '已关闭' }}</el-tag>
            </div>
            <div class="history-item-meta muted">
              <span>{{ typeLabel(row.type) }}</span>
              <span>· #{{ row.id }}</span>
              <span v-if="(row.class_names || row.group_names || []).length">
                · {{ (row.class_names || row.group_names || []).join('、') }}
              </span>
              <span v-if="row.created_at">· {{ row.created_at }}</span>
              <span v-if="auth.isAdmin && row.created_by">· {{ row.created_by }}</span>
            </div>
          </div>
          <div class="history-item-actions">
            <el-button
              v-if="canRelaunch(row.type)"
              size="small"
              :icon="RefreshRight"
              @click.stop="relaunchFromList(row)"
            >再次发起</el-button>
          </div>
        </div>
      </div>

      <template #footer>
        <div v-if="filteredSessions.length > historyPageSize" class="drawer-foot is-end">
          <el-pagination
            v-model:current-page="historyPage"
            :page-size="historyPageSize"
            :total="filteredSessions.length"
            layout="prev, pager, next, total"
            small
            background
          />
        </div>
      </template>
    </el-drawer>

    <!-- 小测历史记录对话框 -->
    <el-dialog
      v-model="quizHistoryVisible"
      title="随堂小测历史"
      :width="isMobile ? '95%' : '900px'"
      :close-on-click-modal="false"
      append-to-body
    >
      <div class="quiz-history-toolbar">
        <el-input
          v-model="quizHistoryKeyword"
          placeholder="按标题或题干关键词搜索"
          clearable
          class="quiz-history-keyword"
          @keyup.enter="reloadQuizHistory(true)"
          @clear="reloadQuizHistory(true)"
        />
        <el-button @click="reloadQuizHistory(true)">搜索</el-button>
        <el-button @click="reloadQuizHistory(false)" :loading="quizHistoryLoading">刷新</el-button>
      </div>
      <div v-if="isMobile" v-loading="quizHistoryLoading" class="mobile-list-scroll" style="margin-top: 12px">
        <MobileListCard v-for="row in quizHistoryItems" :key="row.id">
          <template #title>{{ row.title || '(无标题)' }}</template>
          <template #status>
            <el-tag size="small" :type="row.question_type === 'judge' ? 'info' : (row.question_type === 'multiple' ? 'warning' : 'success')">
              {{ row.question_type === 'single' ? '单选' : row.question_type === 'multiple' ? '多选' : row.question_type === 'judge' ? '判断' : row.question_type }}
            </el-tag>
          </template>
          <template #meta>
            <span>{{ formatHistoryTime(row.created_at) }}</span>
            <span>响应 {{ row.response_count }} / {{ row.target_count }}</span>
            <span>正确率 {{ row.response_count > 0 ? `${row.accuracy}%` : '-' }}</span>
          </template>
          <template #extra>
            <div v-if="row.stem || row.question" class="quiz-history-stem">{{ row.stem || row.question }}</div>
            <div class="quiz-history-card-actions">
              <el-button size="small" type="primary" link @click="reuseQuizFromHistory(row)">再次发起</el-button>
            </div>
          </template>
        </MobileListCard>
        <el-empty v-if="!quizHistoryItems.length && !quizHistoryLoading" description="暂无历史小测" :image-size="60" />
      </div>
      <el-table
        v-else
        v-loading="quizHistoryLoading"
        :data="quizHistoryItems"
        size="small"
        max-height="480"
        style="margin-top: 12px"
        empty-text="暂无历史小测"
      >
        <el-table-column label="题型" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.question_type === 'judge' ? 'info' : (row.question_type === 'multiple' ? 'warning' : 'success')">
              {{ row.question_type === 'single' ? '单选' : row.question_type === 'multiple' ? '多选' : row.question_type === 'judge' ? '判断' : row.question_type }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="标题 / 题干" min-width="260">
          <template #default="{ row }">
            <div class="quiz-history-title">{{ row.title || '(无标题)' }}</div>
            <div class="quiz-history-stem" :title="row.stem">{{ row.stem || row.question }}</div>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="160">
          <template #default="{ row }">{{ formatHistoryTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="响应" width="80" align="center">
          <template #default="{ row }">{{ row.response_count }} / {{ row.target_count }}</template>
        </el-table-column>
        <el-table-column label="正确率" width="90" align="center">
          <template #default="{ row }">
            <span v-if="row.response_count > 0">{{ row.accuracy }}%</span>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="110" :fixed="isMobile ? false : 'right'">
          <template #default="{ row }">
            <el-button size="small" type="primary" link @click="reuseQuizFromHistory(row)">再次发起</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="quiz-history-pager">
        <el-pagination
          background
          :layout="isMobile ? 'prev, pager, next' : 'total, prev, pager, next'"
          :total="quizHistoryTotal"
          :page-size="quizHistoryPageSize"
          :current-page="quizHistoryPage"
          @current-change="onQuizHistoryPageChange"
        />
      </div>
    </el-dialog>

    <!-- 随机选人动画弹窗：头像轮盘 → 缓动停人 → 金圈揭晓；点击画面跳过直达结果 -->
    <teleport to="body">
      <div v-if="pickAnimVisible" class="pick-overlay" @click="onPickOverlayClick">
        <div class="pick-anim-box">
          <div class="pick-anim-title">{{ pickAnimTitle }}</div>
          <div class="pick-anim-subtitle">
            <template v-if="pickAnimDone">
              {{ pickWinners.length > 1 ? `恭喜 ${pickWinners.length} 位同学被选中！` : '恭喜被选中！' }}
            </template>
            <template v-else-if="pickWinners.length > 1">
              正在抽选第 <b class="pick-anim-hl">{{ pickAnimIndex + 1 }} / {{ pickWinners.length }}</b> 位…
            </template>
            <template v-else>正在抽选…</template>
          </div>

          <div class="pick-anim-stage">
            <!-- 卷轴滚动 -->
            <div v-if="pickStageMode === 'reel'" class="pick-reel">
              <div
                class="pick-strip"
                :style="pickStripStyle"
                @transitionend="(e: TransitionEvent) => e.propertyName === 'transform' && onPickStripTransitionEnd()"
              >
                <div v-for="(s, i) in pickReelItems" :key="i" class="pick-reel-item">
                  <div class="pick-avatar" :style="pickAvatarStyle(s)"><span class="pick-avatar-init">{{ pickInitial(s) }}</span></div>
                  <div class="pick-reel-name">{{ s.name }}</div>
                </div>
              </div>
            </div>
            <!-- 揭晓卡片（单人逐个 / 最终结果），每人一卡：头像+光环+姓名 -->
            <div v-else class="pick-winner-grid" :class="{ 'pick-winner-grid-multi': pickWinners.length > 1 }">
              <div v-for="(w, i) in pickWinners" :key="w.id" class="pick-winner-card" :style="{ animationDelay: `${i * 0.12}s` }">
                <div class="pick-av-wrap">
                  <div class="pick-ring"></div>
                  <div class="pick-avatar" :style="pickAvatarStyle(w)"><span class="pick-avatar-init">{{ pickInitial(w) }}</span></div>
                </div>
                <div class="pick-winner-name">{{ w.name }}</div>
              </div>
            </div>
          </div>

          <div style="min-height: 56px">
            <el-button v-if="pickAnimDone" type="primary" size="large" @click="closePickAnim">确 定</el-button>
            <div v-else class="pick-anim-hint">点击画面任意处：跳过动画，直达结果</div>
          </div>
        </div>
      </div>
    </teleport>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'Interactions' })
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { createLatestRequest } from '@/utils/latestRequest'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { useGroupsStore } from '@/stores/groups'
import { listStudentClasses } from '@/api/students'
import { useAuthStore } from '@/stores/auth'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'

const auth = useAuthStore()
import { useIsMobile } from '@/utils/responsive'
import {
  Aim,
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Avatar,
  CircleClose,
  Clock,
  DataAnalysis,
  Delete,
  Download,
  EditPen,
  Lightning,
  Monitor,
  Plus,
  Promotion,
  Refresh,
  RefreshRight,
  Setting,
  Timer,
} from '@element-plus/icons-vue'
import type { Component } from 'vue'
import {
  closeInteractionSession,
  getInteractionDetail,
  listInteractionSessions,
  listQuizHistory,
  showPollResultsToStudents,
  startPoll,
  startQuickAnswer,
  startRollcall,
  startRandomPick,
  revealRandomPick,
  startQuickQuiz,
  showQuickQuizResults,
  startNumberBomb,
  type InteractionDetailResponse,
  type InteractionListItem,
  type InteractionType,
  type NumberBombExtras,
  type QuizHistoryItem,
  type RandomPickCandidate,
  type RandomPickRoundInfo,
  type QuizSessionExtras,
  type QuizStats,
  type QuizOptionInput,
} from '@/api/classroom'
import CheckinBanner from '@/components/classroom/CheckinBanner.vue'
import TargetSelectorBar from '@/components/classroom/TargetSelectorBar.vue'
import ActivityCard from '@/components/classroom/ActivityCard.vue'
import InteractionProgressHeader from '@/components/classroom/InteractionProgressHeader.vue'
import PollResultCard from '@/components/classroom/PollResultCard.vue'
import QuickAnswerResultCard from '@/components/classroom/QuickAnswerResultCard.vue'
import NumberBombStage from '@/components/classroom/NumberBombStage.vue'
import RespondentName from '@/components/classroom/RespondentName.vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiProgressBar from '@/components/ui/UiProgressBar.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'

const devicesStore = useDevicesStore()
const groupsStore = useGroupsStore()
const adminWs = useAdminWebSocketStore()
const isMobile = useIsMobile(900)

const targetLoading = ref(false)
const groupIds = ref<number[]>([])
const deviceIds = ref<string[]>([])

// ── 智能目标选择 ──────────────────────────────────────────────────
// auto 模式：随 checkin/online 实时同步；任意手动改动 → manual；点"重置自动"回 auto。
type TargetMode = 'auto' | 'manual'
const targetMode = ref<TargetMode>('auto')

const autoSelectionKind = computed<'checkin' | 'online' | 'empty'>(() => {
  if (devicesStore.checkinSessionActive && devicesStore.checkedInDeviceIdSet.size > 0) {
    return 'checkin'
  }
  if (devicesStore.devices.some(d => d.online)) {
    return 'online'
  }
  return 'empty'
})

const autoDeviceIds = computed<string[]>(() => {
  if (autoSelectionKind.value === 'checkin') return [...devicesStore.checkedInDeviceIds]
  if (autoSelectionKind.value === 'online') {
    return devicesStore.devices.filter(d => d.online).map(d => d.id)
  }
  return []
})

const checkinCount = computed(() => devicesStore.checkedInDeviceIdSet.size)
const onlineCountForBar = computed(() => devicesStore.devices.filter(d => d.online).length)

/** auto 模式下，自动选择跟着 checkin/online 集合同步。
 *  使用 stringify 后的快照作为依赖，避免数组引用相同但内容变化时漏触发。 */
watch(
  () => JSON.stringify(autoDeviceIds.value),
  () => {
    if (targetMode.value !== 'auto') return
    deviceIds.value = [...autoDeviceIds.value]
    // auto 模式下不混用班级，避免 server 端目标计算重复（已通过 device_ids 精确指定）
    if (groupIds.value.length) groupIds.value = []
  },
)

/** 父组件入口：用户在 popover/快捷按钮里改动目标 → 切到 manual。 */
function onTargetUpdateGroupIds(v: number[]) {
  targetMode.value = 'manual'
  groupIds.value = v
}
function onTargetUpdateDeviceIds(v: string[]) {
  targetMode.value = 'manual'
  deviceIds.value = v
}

/** 用户点"重置自动"：回到 auto，立刻应用一次。 */
function resetTargetAuto() {
  targetMode.value = 'auto'
  deviceIds.value = [...autoDeviceIds.value]
  groupIds.value = []
  ElMessage.success(`已恢复自动模式（${autoSelectionKind.value === 'checkin' ? '已签到' : autoSelectionKind.value === 'online' ? '在线' : '待签到'}）`)
}

const sessionsLoading = ref(false)
const sessions = ref<InteractionListItem[]>([])
// 历史筛选：按班级（来自「学生管理」班级，已并入设备分组名）/ 按学生 / 按类别
const historyClassFilter = ref<string>('')
const historyStudentFilter = ref('')
const historyTypeFilter = ref<string>('')
const historyClassOptions = ref<string[]>([])
const historyTypeOptions = [
  { label: '点名', value: 'rollcall' },
  { label: '抢答', value: 'quick_answer' },
  { label: '投票', value: 'poll' },
  { label: '随机选人', value: 'random_pick' },
  { label: '随堂小测', value: 'quick_quiz' },
  { label: '数字炸弹', value: 'number_bomb' },
]
// 历史分页（避免一次性渲染上千行导致打开「历史」瞬间卡顿）
const historyPage = ref(1)
const historyPageSize = ref(20)

const filteredSessions = computed<InteractionListItem[]>(() => {
  let list = sessions.value
  if (historyTypeFilter.value) {
    list = list.filter(s => s.type === historyTypeFilter.value)
  }
  const cls = (historyClassFilter.value || '').trim()
  if (cls) {
    list = list.filter(s => (s.class_names || s.group_names || []).includes(cls))
  }
  const kw = historyStudentFilter.value.trim().toLowerCase()
  if (kw) {
    list = list.filter(s => (s.students || []).some(n => n.toLowerCase().includes(kw)))
  }
  return list
})

const pagedSessions = computed<InteractionListItem[]>(() => {
  const start = (historyPage.value - 1) * historyPageSize.value
  return filteredSessions.value.slice(start, start + historyPageSize.value)
})

// 筛选条件变化后回到第一页
watch([historyClassFilter, historyStudentFilter, historyTypeFilter, sessions], () => {
  historyPage.value = 1
})

async function loadHistoryClassOptions() {
  try {
    const res = await listStudentClasses()
    if (res.ok) historyClassOptions.value = res.classes
  } catch {
    // 班级列表加载失败不影响历史浏览
  }
}

/** 名册抽选的班级下拉数据源（与历史筛选共用一份数据）。 */
const rosterClassOptions = computed(() => historyClassOptions.value)

const activeTab = ref<'rollcall' | 'quick_answer' | 'poll' | 'random_pick' | 'quick_quiz' | 'number_bomb'>('rollcall')

const rollcallTitle = ref('')
const rollcallDuration = ref(60)
const rollcallDurationPreset = ref<number>(60)
const quickQuestion = ref('')
const quickDuration = ref(30)
const quickDurationPreset = ref<number>(30)
const pollQuestion = ref('')
const pollDuration = ref(120)
const pollDurationPreset = ref<number>(120)
const pollOptions = ref<string[]>(['选项 A', '选项 B'])

interface PollTemplate { name: string; title: string; options: string[] }

const pollTemplates: PollTemplate[] = [
  { name: '同意/反对', title: '请投票：是否同意？', options: ['同意', '反对'] },
  { name: '是/否', title: '请选择：是 / 否', options: ['是', '否'] },
  { name: '懂了/没懂', title: '本节内容你听懂了吗？', options: ['懂了', '没懂'] },
  { name: 'A/B/C/D', title: '请选择答案', options: ['A', 'B', 'C', 'D'] },
  { name: '1-5 评分', title: '请给本节课打分（1-5）', options: ['1 分', '2 分', '3 分', '4 分', '5 分'] },
]

/** 应用快速模板：用模板预设覆盖问题与选项（用户随后仍可自由编辑问题）。 */
function applyPollTemplate(tpl: PollTemplate) {
  pollQuestion.value = tpl.title
  pollOptions.value = [...tpl.options]
}

function movePollOption(idx: number, dir: -1 | 1) {
  const target = idx + dir
  if (target < 0 || target >= pollOptions.value.length) return
  const arr = [...pollOptions.value]
  const [item] = arr.splice(idx, 1)
  arr.splice(target, 0, item)
  pollOptions.value = arr
}

function onRollcallDurationPreset(v: number | string | boolean | undefined) {
  const n = Number(v)
  if (n > 0) rollcallDuration.value = n
}

function onQuickDurationPreset(v: number | string | boolean | undefined) {
  const n = Number(v)
  if (n > 0) quickDuration.value = n
}

function onPollDurationPreset(v: number | string | boolean | undefined) {
  const n = Number(v)
  if (n > 0) pollDuration.value = n
}

function onQuizDurationPreset(v: number | string | boolean | undefined) {
  const n = Number(v)
  if (n > 0) quizDuration.value = n
}

const startingRollcall = ref(false)
const startingQuick = ref(false)
const startingPoll = ref(false)
const startingRandomPick = ref(false)
const startingQuiz = ref(false)
const startingNumberBomb = ref(false)
const showingQuizResults = ref(false)

const bombTitle = ref('')
const bombRangePreset = ref<'1-50' | '1-100' | '1-200' | 'custom'>('1-100')
const bombMinVal = ref(1)
const bombMaxVal = ref(100)
const bombMode = ref<'random' | 'manual'>('random')
const bombManualInput = ref('')
const bombChoicesCount = ref(6)
const bombTurnTimeoutSec = ref(12)
const bombEnableEffects = ref(true)

function onBombRangePreset(v: string | number | boolean | undefined) {
  if (v === '1-50') { bombMinVal.value = 1; bombMaxVal.value = 50 }
  else if (v === '1-100') { bombMinVal.value = 1; bombMaxVal.value = 100 }
  else if (v === '1-200') { bombMinVal.value = 1; bombMaxVal.value = 200 }
}

// 小测编辑状态
const quizTitle = ref('')
const quizType = ref<'single' | 'multiple' | 'judge'>('single')
const quizStem = ref('')
const quizStemImages = ref<string[]>([])
const quizOptions = ref<QuizOptionInput[]>([
  { text: '', images: [] },
  { text: '', images: [] },
])
const quizCorrect = ref<number[]>([])
const quizAnalysis = ref('')
const quizDuration = ref(120)
const quizDurationPreset = ref<number>(120)
const quizSourceQuestionId = ref<number | null>(null)
const quizSourceBankId = ref<number | null>(null)

const drawerTabItems: Array<{ value: 'rollcall' | 'quick_answer' | 'poll' | 'random_pick' | 'quick_quiz' | 'number_bomb'; label: string; icon: Component }> = [
  { value: 'quick_answer', label: '抢答', icon: Lightning },
  { value: 'random_pick', label: '选人', icon: Aim },
  { value: 'number_bomb', label: '炸弹', icon: Timer },
  { value: 'poll', label: '投票', icon: DataAnalysis },
  { value: 'quick_quiz', label: '小测', icon: EditPen },
  { value: 'rollcall', label: '点名', icon: Avatar },
]

const activeTabIcon = computed(() => typeIconComponent(activeTab.value))
const activeTabSubmitLabel = computed(() => {
  const m: Record<string, string> = {
    rollcall: '发起点名',
    quick_answer: '发起抢答',
    poll: '发起投票',
    random_pick: randomPickPoolMode.value === 'devices' && randomPickMode.value === 'designated'
      ? `按指定开始选人${designatedDeviceIds.value.length ? ` (${designatedDeviceIds.value.length})` : ''}`
      : '开始选人',
    quick_quiz: '发起小测',
    number_bomb: '开启数字炸弹',
  }
  return m[activeTab.value] || '立即发起'
})
const drawerSubmitting = computed(() => {
  if (activeTab.value === 'rollcall') return startingRollcall.value
  if (activeTab.value === 'quick_answer') return startingQuick.value
  if (activeTab.value === 'poll') return startingPoll.value
  if (activeTab.value === 'random_pick') return startingRandomPick.value
  if (activeTab.value === 'number_bomb') return startingNumberBomb.value
  return startingQuiz.value
})
const drawerTargetSummary = computed(() => {
  if (activeTab.value === 'random_pick' && randomPickPoolMode.value === 'roster') {
    return rosterClassNames.value.length
      ? `名册抽选 · 已选 ${rosterClassNames.value.length} 个班级`
      : '名册抽选 · 请选择班级'
  }
  if (targetMode.value === 'auto') {
    if (autoSelectionKind.value === 'checkin') return `下发目标：自动·已签到 ${checkinCount.value} 人`
    if (autoSelectionKind.value === 'online') return `下发目标：自动·在线 ${onlineCountForBar.value} 台`
    return '下发目标：自动（全部设备）'
  }
  const parts: string[] = []
  if (groupIds.value.length) parts.push(`${groupIds.value.length} 个班级`)
  if (deviceIds.value.length) parts.push(`${deviceIds.value.length} 台设备`)
  return parts.length ? `下发目标：手动 · ${parts.join(' + ')}` : '下发目标：全部设备'
})
function submitActiveTab() {
  if (activeTab.value === 'rollcall') return doStartRollcall()
  if (activeTab.value === 'quick_answer') return doStartQuickAnswer()
  if (activeTab.value === 'poll') return doStartPoll()
  if (activeTab.value === 'random_pick') return doStartRandomPick(true)
  if (activeTab.value === 'number_bomb') return doStartNumberBomb()
  return doStartQuiz()
}
function toggleDesignatedDevice(deviceId: string) {
  const idx = designatedDeviceIds.value.indexOf(deviceId)
  if (idx >= 0) {
    designatedDeviceIds.value = designatedDeviceIds.value.filter(id => id !== deviceId)
  } else {
    designatedDeviceIds.value = [...designatedDeviceIds.value, deviceId]
  }
}

// 小测历史记录
const quizHistoryVisible = ref(false)
const quizHistoryLoading = ref(false)
const quizHistoryItems = ref<QuizHistoryItem[]>([])
const quizHistoryTotal = ref(0)
const quizHistoryPage = ref(1)
const quizHistoryPageSize = 10
const quizHistoryKeyword = ref('')

const randomPickTitle = ref('随机选人')
const randomPickCount = ref(1)
const randomPickMode = ref<'random' | 'designated'>('random')
const designatedDeviceIds = ref<string[]>([])
const lastPickResult = ref<RandomPickCandidate[] | null>(null)
// 抽取范围：devices = 在线/签到设备；roster = 班级名册（无需设备）
const randomPickPoolMode = ref<'devices' | 'roster'>('devices')
const rosterClassNames = ref<string[]>([])
const currentPoolKind = ref<'devices' | 'roster'>('devices')
/** 当前会话是否名册抽选（表格隐藏 班级/在线 列） */
const isRosterSession = computed(() => currentDetail.value?.session.type === 'random_pick' && currentPoolKind.value === 'roster')
// 抽取动画开关（记忆上次选择）。关闭 = 教师端与学生端同步跳过动画直接揭晓
const RANDOM_PICK_ANIM_KEY = 'interaction.randomPick.playAnim'
const randomPickPlayAnim = ref(localStorage.getItem(RANDOM_PICK_ANIM_KEY) !== '0')
watch(randomPickPlayAnim, v => {
  try { localStorage.setItem(RANDOM_PICK_ANIM_KEY, v ? '1' : '0') } catch { /* 隐私模式忽略 */ }
})
// 一轮制进度（发起后更新；历史会话不回填）
const pickRoundInfo = ref<RandomPickRoundInfo | null>(null)

// 切到名册模式时按需加载班级下拉（用户可能从未打开过历史抽屉）
watch(randomPickPoolMode, mode => {
  if (mode === 'roster' && !historyClassOptions.value.length) loadHistoryClassOptions()
})

// ── 选人动画状态：头像轮盘（卷轴滚动 → 缓动停人 → 金圈揭晓） ──
const PICK_REEL_ITEM_H = 150
const PICK_DURS = [4200, 2600, 2200, 2000, 2000] // 多人连抽时逐个缩短
const pickAnimVisible = ref(false)
const pickAnimDone = ref(false)
const pickAnimTitle = ref('随机选人')
const pickStageMode = ref<'reel' | 'cards'>('reel')
const pickReelItems = ref<RandomPickCandidate[]>([])
const pickReelBlurring = ref(true)
const pickWinners = ref<RandomPickCandidate[]>([]) // reel 阶段=全部获奖者；cards 阶段=当前展示
const pickAnimIndex = ref(0)
const pickStripStyle = ref<Record<string, string>>({})

let pickGen = 0                  // 播放代号：新一次播放/关闭后旧回调全部失效
let pickReelSeq = 0              // 卷轴段号：startReel 递增，旧段的 transitionend 一律忽略
const pickTimers = new Set<number>() // 全部 setTimeout 句柄，关闭/卸载时统一清理

function pickSetTimeout(fn: () => void, ms: number): number {
  const id = window.setTimeout(() => { pickTimers.delete(id); fn() }, ms)
  pickTimers.add(id)
  return id
}

function clearPickTimers() {
  for (const id of pickTimers) window.clearTimeout(id)
  pickTimers.clear()
}

const _PICK_PALETTE: [string, string][] = [
  ['#f43f5e', '#fb7185'], ['#8b5cf6', '#a78bfa'], ['#0ea5e9', '#38bdf8'], ['#10b981', '#34d399'],
  ['#f59e0b', '#fbbf24'], ['#ec4899', '#f472b6'], ['#6366f1', '#818cf8'], ['#14b8a6', '#2dd4bf'],
]
function pickInitial(c: RandomPickCandidate): string { return (c.name || '?').trim().charAt(0) || '?' }
function pickAvatarStyle(c: RandomPickCandidate): Record<string, string> {
  let h = 0
  for (const ch of c.name || '') h = (h * 31 + ch.charCodeAt(0)) >>> 0
  const [c1, c2] = _PICK_PALETTE[h % _PICK_PALETTE.length]
  return { background: `linear-gradient(135deg, ${c1}, ${c2})` }
}

/** 目标表格行（InteractionTarget）复用同一套头像渲染 */
function targetInitial(row: { id: string; name: string; bound_student_name?: string }): string {
  return (row.bound_student_name || row.name || '?').trim().charAt(0) || '?'
}
function targetAvatarStyle(row: { id: string; name: string; bound_student_name?: string; avatar_file_id?: string }): Record<string, string> {
  return pickAvatarStyle({
    id: row.id,
    name: row.bound_student_name || row.name || row.id,
    avatar_file_id: row.avatar_file_id || ''
  })
}

/** 撒花粒子（fixed 定位，动画结束自删） */
function pickBurst(n = 30) {
  const colors = ['#ffd45e', '#ff4757', '#5865f2', '#7bed9f', '#ff9ff3', '#70a1ff']
  const stage = document.querySelector('.pick-anim-stage')?.getBoundingClientRect()
  if (!stage) return
  const cx = stage.left + stage.width / 2
  const cy = stage.top + stage.height / 2
  for (let i = 0; i < n; i++) {
    const s = document.createElement('i')
    s.className = 'pick-confetti'
    s.style.left = `${cx}px`
    s.style.top = `${cy}px`
    s.style.setProperty('--dx', `${((Math.random() * 2 - 1) * 280).toFixed(0)}px`)
    s.style.setProperty('--dy', `${(-80 - Math.random() * 260).toFixed(0)}px`)
    s.style.setProperty('--rot', `${((Math.random() * 2 - 1) * 720).toFixed(0)}deg`)
    s.style.background = colors[i % colors.length]
    document.body.appendChild(s)
    pickSetTimeout(() => s.remove(), 1000)
  }
}

const currentSessionId = ref<number>(0)
const currentLoading = ref(false)
const closingCurrent = ref(false)
const currentDetail = ref<InteractionDetailResponse | null>(null)
const showingPollResults = ref(false)

let refreshTimer: number | undefined
let unsubscribeInteractionWs: (() => void) | null = null

const onlineDevices = computed(() => devicesStore.devices.filter(d => d.online))

// ── 新布局：启动器卡片 + Drawer ────────────────────────────────────
const launchDrawerVisible = ref(false)
const historyDrawerVisible = ref(false)

const TYPE_LABELS: Record<string, string> = {
  rollcall: '点名',
  quick_answer: '抢答',
  poll: '投票',
  random_pick: '随机选人',
  quick_quiz: '随堂小测',
  number_bomb: '数字炸弹',
}

const TYPE_ICONS: Record<string, Component> = {
  rollcall: Avatar,
  quick_answer: Lightning,
  poll: DataAnalysis,
  random_pick: Aim,
  quick_quiz: EditPen,
  number_bomb: Timer,
}

function typeLabel(t: string): string { return TYPE_LABELS[t] || t }
function typeIconComponent(t: string): Component { return TYPE_ICONS[t] || Avatar }

const currentTypeName = computed(() => typeLabel(currentDetail.value?.session.type || ''))
const currentTypeIcon = computed(() => typeIconComponent(currentDetail.value?.session.type || ''))

const launchDrawerTitle = computed(() => `发起 · ${typeLabel(activeTab.value)}`)

const recentSessionsPreview = computed(() => sessions.value.slice(0, 3))

/** 启动器卡片配置（含「上次」摘要与快捷操作）。 */
const activityCards = computed(() => {
  const lastByType: Record<string, InteractionListItem | undefined> = {}
  for (const s of sessions.value) {
    if (!lastByType[s.type]) lastByType[s.type] = s
  }
  function summary(t: InteractionType, fallback: string): string {
    const s = lastByType[t]
    if (!s) return ''
    const q = (s.question || s.title || '').trim()
    if (!q) return s.created_at ? `${fallback} · ${s.created_at.slice(5, 16)}` : ''
    return q.length > 22 ? q.slice(0, 22) + '…' : q
  }
  return [
    {
      type: 'quick_answer' as InteractionType,
      name: '抢答',
      description: '比拼反应时间，第一名即时揭晓',
      lastSummary: summary('quick_answer', '上次抢答'),
      quickActionLabel: lastByType.quick_answer ? '再用上次' : '立即抢答',
    },
    {
      type: 'random_pick' as InteractionType,
      name: '随机选人',
      description: '抽签式选学生回答，支持名册与指定',
      lastSummary: summary('random_pick', '上次选人'),
      quickActionLabel: `直接抽 ${randomPickCount.value} 人`,
    },
    {
      type: 'number_bomb' as InteractionType,
      name: '数字炸弹',
      description: '全班轮转随机选数缩区间，引爆数字即中雷',
      lastSummary: summary('number_bomb', '上次数字炸弹'),
      quickActionLabel: '极速开局',
    },
    {
      type: 'poll' as InteractionType,
      name: '投票',
      description: '多选项实时图表与多维统计',
      lastSummary: summary('poll', '上次投票'),
      quickActionLabel: lastByType.poll ? '复用上次' : '',
    },
    {
      type: 'quick_quiz' as InteractionType,
      name: '随堂小测',
      description: '单选/多选/判断，自动判分与讲评',
      lastSummary: summary('quick_quiz', '上次小测'),
      quickActionLabel: '发起小测',
    },
    {
      type: 'rollcall' as InteractionType,
      name: '点名',
      description: '快速课堂签到，缺勤名单置顶核对',
      lastSummary: summary('rollcall', '上次点名'),
      quickActionLabel: '立即点名',
    },
  ]
})

/** 启动器卡片右侧快捷入口 */
function quickLaunchCard(type: InteractionType) {
  const last = sessions.value.find(s => s.type === type)
  if (type === 'quick_answer') {
    if (last?.question) quickQuestion.value = last.question
    doStartQuickAnswer()
    return
  }
  if (type === 'random_pick') {
    doStartRandomPick(true)
    return
  }
  if (type === 'number_bomb') {
    doStartNumberBomb()
    return
  }
  if (type === 'rollcall') {
    if (last?.title) rollcallTitle.value = last.title
    doStartRollcall()
    return
  }
  if (type === 'poll' && last) {
    relaunchFromList(last)
    return
  }
  if (type === 'quick_quiz') {
    openLaunch('quick_quiz')
    return
  }
  openLaunch(type)
}

/** 返回互动大厅 */
function backToLauncher() {
  stopAutoRefresh()
  currentDetail.value = null
  currentSessionId.value = 0
  loadSessions()
}

/** 改题再发：预填当前内容后打开抽屉 */
function openEditAndRelaunch() {
  const d = currentDetail.value
  if (!d) return
  if (d.session.type === 'number_bomb') {
    const ex = ((d.session as any).extras || {}) as Partial<NumberBombExtras>
    bombTitle.value = d.session.title || ''
    if (typeof ex.min_val === 'number') bombMinVal.value = ex.min_val
    if (typeof ex.max_val === 'number') bombMaxVal.value = ex.max_val
    bombRangePreset.value = (
      bombMinVal.value === 1 && bombMaxVal.value === 50 ? '1-50'
        : bombMinVal.value === 1 && bombMaxVal.value === 100 ? '1-100'
          : bombMinVal.value === 1 && bombMaxVal.value === 200 ? '1-200'
            : 'custom'
    )
    if (typeof ex.choices_count === 'number') bombChoicesCount.value = ex.choices_count
    if (typeof ex.turn_timeout_sec === 'number') bombTurnTimeoutSec.value = ex.turn_timeout_sec
    if (typeof ex.enable_effects === 'boolean') bombEnableEffects.value = ex.enable_effects
    bombMode.value = 'random'
    bombManualInput.value = ''
    openLaunch('number_bomb')
    return
  }
  prefillForRelaunch({
    type: d.session.type,
    title: d.session.title,
    question: d.session.question,
    options: d.session.options,
  })
  openLaunch(d.session.type)
}

/** 打开发起 Drawer；如指定类型则切换到该 Tab。 */
function openLaunch(type?: InteractionType) {
  if (type) activeTab.value = type
  launchDrawerVisible.value = true
}

/** 历史抽屉点击行：打开会话结果（关闭历史抽屉）。 */
async function openSessionFromHistory(row: InteractionListItem) {
  historyDrawerVisible.value = false
  currentSessionId.value = row.id
  await refreshCurrent()
}

/** 打开历史抽屉时顺带刷新一次列表，避免显示陈旧数据。 */
function onOpenHistory() {
  historyDrawerVisible.value = true
  historyPage.value = 1
  loadHistoryClassOptions()
  loadSessions()
}

const canShowPollResults = computed(() => {
  const detail = currentDetail.value
  if (!detail) return false
  return detail.session.type === 'poll' && detail.session.status !== 'active' && detail.session.id > 0
})

const currentQuizExtras = computed<QuizSessionExtras | null>(() => {
  const detail = currentDetail.value
  if (!detail || detail.session.type !== 'quick_quiz') return null
  const ex = (detail.session as any).extras
  return (ex && typeof ex === 'object') ? ex as QuizSessionExtras : null
})

const currentQuizStats = computed<QuizStats>(() => {
  const s = currentDetail.value?.stats.quiz
  return s || {
    question_type: 'single',
    option_count: 0,
    correct_count: 0,
    per_option_counts: [],
    accuracy: 0,
    results_revealed: false,
  }
})

const quizTypeLabel = computed(() => {
  const m: Record<string, string> = { single: '单选题', multiple: '多选题', judge: '判断题' }
  return m[currentQuizExtras.value?.question_type || 'single'] || '题目'
})

const quizResponseByDevice = computed<Record<string, { selected: number[]; is_correct: boolean }>>(() => {
  const out: Record<string, { selected: number[]; is_correct: boolean }> = {}
  for (const r of currentDetail.value?.responses || []) {
    out[r.device_id] = {
      selected: (r.selected as number[] | undefined) || [],
      is_correct: !!r.is_correct,
    }
  }
  return out
})

const canShowQuizResults = computed(() => {
  const d = currentDetail.value
  if (!d) return false
  if (d.session.type !== 'quick_quiz') return false
  return d.session.id > 0
})

// ── 随堂小测：悬停看名单 ──────────────────────────
/** 原生 title 悬停名单（纯文本，无需转义）：已签到学生名优先，否则设备名。 */
function quizVoterNamesLabel(idx: number): string {
  const byDev = quizResponseByDevice.value
  const names: string[] = []
  for (const t of currentDetail.value?.targets || []) {
    if (byDev[t.id]?.selected?.includes(idx)) names.push(t.bound_student_name || t.name || t.id)
  }
  if (!names.length) return '暂无人选'
  const CAP = 20
  return names.length <= CAP ? names.join('、') : names.slice(0, CAP).join('、') + `…等 ${names.length} 人`
}

// ── 点名 / 小测 / 选人专属视图筛选与派生指标 ─────────────────────
const rollcallFilter = ref<'all' | 'present' | 'absent'>('all')
const rollcallSearch = ref('')

const rollcallPresentCount = computed(() =>
  (currentDetail.value?.targets || []).filter(t => t.responded).length,
)
const rollcallAbsentTargets = computed(() =>
  (currentDetail.value?.targets || []).filter(t => !t.responded),
)
const rollcallRate = computed(() => {
  const total = currentDetail.value?.stats.target_count || 0
  if (!total) return 0
  return Math.min(100, Math.round((rollcallPresentCount.value / total) * 100))
})
const rollcallFilterOptions = computed(() => [
  { label: `全部 (${currentDetail.value?.targets?.length || 0})`, value: 'all' },
  { label: `已签到 (${rollcallPresentCount.value})`, value: 'present' },
  { label: `未签到 (${rollcallAbsentTargets.value.length})`, value: 'absent' },
])
const filteredRollcallTargets = computed(() => {
  let list = currentDetail.value?.targets || []
  if (rollcallFilter.value === 'present') list = list.filter(t => t.responded)
  else if (rollcallFilter.value === 'absent') list = list.filter(t => !t.responded)
  const kw = rollcallSearch.value.trim().toLowerCase()
  if (kw) {
    list = list.filter(t =>
      (t.bound_student_name || '').toLowerCase().includes(kw) ||
      (t.name || '').toLowerCase().includes(kw) ||
      (t.group_name || '').toLowerCase().includes(kw),
    )
  }
  return list
})

function exportRollcallCSV() {
  const d = currentDetail.value
  if (!d) return
  const header = ['学生', '设备名', '班级', '设备状态', '签到状态']
  const rows = (d.targets || []).map(t => [
    t.bound_student_name || '',
    t.name || '',
    t.group_name || '',
    t.status === 'online' ? '在线' : '离线',
    t.responded ? '已签到' : '未签到',
  ])
  const csv = [header, ...rows].map(row => row.map(cell => {
    const s = String(cell ?? '')
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }).join(',')).join('\r\n')
  const blob = new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `rollcall_${d.session.id}_${Date.now()}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

const quizFilter = ref<'all' | 'wrong' | 'correct' | 'pending'>('all')
const quizWrongCount = computed(() => {
  const totalResp = currentDetail.value?.stats.response_count || 0
  return Math.max(0, totalResp - (currentQuizStats.value.correct_count || 0))
})
const quizPendingCount = computed(() => {
  const total = currentDetail.value?.targets?.length || 0
  const byDev = quizResponseByDevice.value
  return (currentDetail.value?.targets || []).filter(t => !byDev[t.id]).length || Math.max(0, total - (currentDetail.value?.stats.response_count || 0))
})
const quizFilterOptions = computed(() => [
  { label: '全部', value: 'all' },
  { label: `答错 (${quizWrongCount.value})`, value: 'wrong' },
  { label: `答对 (${currentQuizStats.value.correct_count || 0})`, value: 'correct' },
  { label: `未答 (${quizPendingCount.value})`, value: 'pending' },
])
const filteredQuizTargets = computed(() => {
  const targets = currentDetail.value?.targets || []
  const byDev = quizResponseByDevice.value
  if (quizFilter.value === 'wrong') return targets.filter(t => byDev[t.id] && !byDev[t.id].is_correct)
  if (quizFilter.value === 'correct') return targets.filter(t => byDev[t.id]?.is_correct)
  if (quizFilter.value === 'pending') return targets.filter(t => !byDev[t.id])
  return targets
})
function quizOptionPercent(idx: number): number {
  const total = currentDetail.value?.stats.response_count || 0
  if (!total) return 0
  const cnt = (currentQuizStats.value.per_option_counts || [])[idx] || 0
  return Math.min(100, Math.round((cnt / total) * 100))
}
const quizTrapOptionIdx = computed(() => {
  const counts = currentQuizStats.value.per_option_counts || []
  const correctSet = new Set(currentQuizExtras.value?.correct_answer || [])
  let bestIdx = -1
  let bestCnt = 0
  counts.forEach((c, idx) => {
    if (!correctSet.has(idx) && c > bestCnt) {
      bestCnt = c
      bestIdx = idx
    }
  })
  return bestCnt > 0 ? bestIdx : -1
})
function onQuizRelaunchCmd(cmd: string) {
  if (cmd === 'history') {
    openLaunch('quick_quiz')
    openQuizHistory()
  } else {
    openLaunch('quick_quiz')
  }
}

const pickPoolFilter = ref<'all' | 'picked' | 'unpicked'>('all')
const pickSearch = ref('')
const pickRoundPercent = computed(() => {
  const info = pickRoundInfo.value
  if (!info || !info.pool_count) return 0
  return Math.min(100, Math.round((info.picked_count / info.pool_count) * 100))
})
const pickRemainingCount = computed<number | null>(() => {
  const info = pickRoundInfo.value
  if (!info || !info.pool_count) return null
  return Math.max(0, info.pool_count - info.picked_count)
})
const pickPoolFilterOptions = computed(() => {
  const total = currentDetail.value?.targets?.length || 0
  const picked = (lastPickResult.value || []).length
  return [
    { label: `全部成员 (${total})`, value: 'all' },
    { label: `本次选中 (${picked})`, value: 'picked' },
    { label: `未选中 (${Math.max(0, total - picked)})`, value: 'unpicked' },
  ]
})
const filteredPickTargets = computed(() => {
  let list = currentDetail.value?.targets || []
  const pickedIds = new Set((lastPickResult.value || []).map(p => p.id))
  if (pickPoolFilter.value === 'picked') list = list.filter(t => pickedIds.has(t.id))
  else if (pickPoolFilter.value === 'unpicked') list = list.filter(t => !pickedIds.has(t.id))
  const kw = pickSearch.value.trim().toLowerCase()
  if (kw) {
    list = list.filter(t => deviceRowLabel(t).toLowerCase().includes(kw))
  }
  return list
})

watch(() => currentDetail.value?.session.id, () => {
  rollcallFilter.value = 'all'
  rollcallSearch.value = ''
  quizFilter.value = 'all'
  pickPoolFilter.value = 'all'
  pickSearch.value = ''
})

/** 抢答 Tab 的「历史题目」下拉：取最近 10 条非空 question。 */
const recentQuickAnswerQuestions = computed<string[]>(() => {
  const seen = new Set<string>()
  const out: string[] = []
  for (const s of sessions.value) {
    if (s.type !== 'quick_answer') continue
    const q = (s.question || '').trim()
    if (!q || seen.has(q)) continue
    seen.add(q)
    out.push(q)
    if (out.length >= 10) break
  }
  return out
})

const RELAUNCH_TAB_BY_TYPE: Partial<Record<InteractionType, 'rollcall' | 'quick_answer' | 'poll' | 'random_pick' | 'quick_quiz' | 'number_bomb'>> = {
  rollcall: 'rollcall',
  quick_answer: 'quick_answer',
  poll: 'poll',
  random_pick: 'random_pick',
  quick_quiz: 'quick_quiz',
  number_bomb: 'number_bomb',
}

function canRelaunch(t: string): boolean {
  return t === 'quick_answer' || t === 'poll' || t === 'rollcall' || t === 'number_bomb'
}

/** 预填表单到对应 Tab。不会自动提交——避免误触。 */
function prefillForRelaunch(item: { type: InteractionType; title: string; question: string; options?: string[] }) {
  const tab = RELAUNCH_TAB_BY_TYPE[item.type]
  if (!tab) return
  activeTab.value = tab
  if (item.type === 'quick_answer') {
    quickQuestion.value = item.question || ''
  } else if (item.type === 'poll') {
    pollQuestion.value = item.question || ''
    if (item.options && item.options.length >= 2) {
      pollOptions.value = [...item.options]
    }
  } else if (item.type === 'rollcall') {
    rollcallTitle.value = item.title || ''
  } else if (item.type === 'number_bomb') {
    bombTitle.value = item.title || ''
  }
}

async function relaunchFromList(row: InteractionListItem) {
  if (!canRelaunch(row.type)) return
  historyDrawerVisible.value = false
  // 列表项不含 options，对投票需要拉详情才能拿到选项
  if (row.type === 'poll') {
    try {
      const res = await getInteractionDetail(row.id)
      if (res.ok) {
        prefillForRelaunch({
          type: 'poll',
          title: res.session.title,
          question: res.session.question,
          options: res.session.options,
        })
        openLaunch('poll')
        ElMessage.success('已预填，请确认后点击「发起投票」')
      }
    } catch { /* api 拦截器已提示 */ }
    return
  }
  prefillForRelaunch({
    type: row.type,
    title: row.title || '',
    question: row.question || '',
  })
  openLaunch(row.type)
}

function relaunchCurrent() {
  const d = currentDetail.value
  if (!d) return
  // 抢答 / 点名 / 随机选人：复用上次设置直接重新发起，减少多余弹窗
  if (d.session.type === 'quick_answer') {
    quickQuestion.value = d.session.question || ''
    doStartQuickAnswer()
    return
  }
  if (d.session.type === 'rollcall') {
    rollcallTitle.value = d.session.title || ''
    doStartRollcall()
    return
  }
  if (d.session.type === 'number_bomb') {
    const ex = ((d.session as any).extras || {}) as Partial<NumberBombExtras>
    bombTitle.value = d.session.title || ''
    if (typeof ex.min_val === 'number') bombMinVal.value = ex.min_val
    if (typeof ex.max_val === 'number') bombMaxVal.value = ex.max_val
    if (typeof ex.choices_count === 'number') bombChoicesCount.value = ex.choices_count
    if (typeof ex.turn_timeout_sec === 'number') bombTurnTimeoutSec.value = ex.turn_timeout_sec
    if (typeof ex.enable_effects === 'boolean') bombEnableEffects.value = ex.enable_effects
    bombMode.value = 'random'
    bombManualInput.value = ''
    doStartNumberBomb()
    return
  }
  if (d.session.type === 'random_pick') {
    if (isRosterSession.value) {
      randomPickPoolMode.value = 'roster'
      const names = [...new Set((d.targets || []).map(t => t.group_name).filter(Boolean))]
      if (names.length) rosterClassNames.value = names
      if (!historyClassOptions.value.length) loadHistoryClassOptions()
    } else {
      randomPickPoolMode.value = 'devices'
    }
    doStartRandomPick(false)
    return
  }
  // 其它类型（投票等）预填表单并打开抽屉，便于确认选项后再发起
  prefillForRelaunch({
    type: d.session.type,
    title: d.session.title,
    question: d.session.question,
    options: d.session.options,
  })
  openLaunch(d.session.type)
}

function letterOf(idx: number): string {
  return 'ABCDEFGH'[idx] || String(idx + 1)
}

// 规范化设备行标签：优先用 store 里的实时计算机名/签到学生名，
// 设备不在 store 时回退到行自带字段，统一套用 deviceDisplayName 格式。
function deviceRowLabel(row: { id?: string; name?: string; bound_student_name?: string }): string {
  // Roster entries represent students, not devices; never append a device label.
  if (row.id?.startsWith('stu:')) {
    const name = [row.bound_student_name, row.name].find(value => value && !value.startsWith('stu:'))
    return name || row.id.slice(4) || '未知学生'
  }
  const d = devicesStore.devices.find(x => x.id === row.id)
  return deviceDisplayName({
    id: row.id,
    name: d?.name || row.name,
    bound_student_name: d?.bound_student_name || row.bound_student_name,
  })
}

async function refreshTargets() {
  targetLoading.value = true
  try {
    await Promise.all([devicesStore.fetchDevices(), groupsStore.fetchGroups()])
  } finally {
    targetLoading.value = false
  }
}

const sessionsGuard = createLatestRequest()
const quizHistoryGuard = createLatestRequest()
const currentDetailGuard = createLatestRequest()

async function loadSessions() {
  const token = sessionsGuard.next()
  sessionsLoading.value = true
  try {
    const res = await listInteractionSessions(1000)
    if (!sessionsGuard.isCurrent(token)) return
    if (res.ok) sessions.value = res.sessions
  } finally {
    if (sessionsGuard.isCurrent(token)) sessionsLoading.value = false
  }
}

/** 计算本次发起实际下发到哪些设备 / 班级。
 *  规则：
 *   1. 用户已选（设备或班级非空）→ 用其选择。
 *   2. 全空 → 兜底：所有已注册设备 ID（含离线），保证晚到/重连设备也能收到。
 *   3. 一台设备都没有 → 返回 null，提示用户。 */
function getDispatchTargets(): { device_ids: string[]; group_ids: number[]; fallback: boolean } | null {
  if (deviceIds.value.length > 0 || groupIds.value.length > 0) {
    return { device_ids: deviceIds.value, group_ids: groupIds.value, fallback: false }
  }
  // 兜底"全部设备"是范围展开:偏好感知剔除大屏(显式选择走上面的分支,不受影响)
  const all = devicesStore.commandTargetIds(devicesStore.devices)
  if (all.length === 0) return null
  return { device_ids: all, group_ids: [], fallback: true }
}

/** 发起前校验；同时把"兜底已生效"的提示给老师看。 */
function ensureTargets(): boolean {
  const tgt = getDispatchTargets()
  if (!tgt) {
    ElMessage.warning('当前没有可用设备')
    return false
  }
  if (tgt.fallback) {
    ElMessage.info(`未选择目标，已自动下发给全部 ${tgt.device_ids.length} 台设备（含离线，上线即接收）`)
  }
  return true
}

function startAutoRefresh() {
  stopAutoRefresh()
  refreshTimer = window.setInterval(() => {
    if (currentSessionId.value > 0 && !currentLoading.value) refreshCurrent()
  }, 2000)
}

function stopAutoRefresh() {
  if (refreshTimer) {
    window.clearInterval(refreshTimer)
    refreshTimer = undefined
  }
}

async function doStartRollcall() {
  const tgt = getDispatchTargets()
  if (!ensureTargets() || !tgt) return
  startingRollcall.value = true
  try {
    const res = await startRollcall({
      device_ids: tgt.device_ids,
      group_ids: tgt.group_ids,
      title: rollcallTitle.value,
      duration_sec: rollcallDuration.value
    })
    if (res.ok) {
      currentDetail.value = res
      currentSessionId.value = res.session.id
      activeTab.value = 'rollcall'
      startAutoRefresh()
      launchDrawerVisible.value = false
      ElMessage.success('点名已发起')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    startingRollcall.value = false
  }
}

async function doStartQuickAnswer() {
  const tgt = getDispatchTargets()
  if (!ensureTargets() || !tgt) return
  startingQuick.value = true
  try {
    const res = await startQuickAnswer({
      device_ids: tgt.device_ids,
      group_ids: tgt.group_ids,
      question: quickQuestion.value,
      duration_sec: quickDuration.value
    })
    if (res.ok) {
      currentDetail.value = res
      currentSessionId.value = res.session.id
      activeTab.value = 'quick_answer'
      startAutoRefresh()
      launchDrawerVisible.value = false
      ElMessage.success('抢答已发起')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    startingQuick.value = false
  }
}

async function doStartPoll() {
  const tgt = getDispatchTargets()
  if (!ensureTargets() || !tgt) return
  startingPoll.value = true
  try {
    const res = await startPoll({
      device_ids: tgt.device_ids,
      group_ids: tgt.group_ids,
      question: pollQuestion.value,
      options: pollOptions.value,
      duration_sec: pollDuration.value
    })
    if (res.ok) {
      currentDetail.value = res
      currentSessionId.value = res.session.id
      activeTab.value = 'poll'
      startAutoRefresh()
      launchDrawerVisible.value = false
      ElMessage.success('投票已发起')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    startingPoll.value = false
  }
}

async function doStartNumberBomb() {
  const tgt = getDispatchTargets()
  if (!ensureTargets() || !tgt) return
  const minV = Math.round(Number(bombMinVal.value))
  const maxV = Math.round(Number(bombMaxVal.value))
  if (!Number.isFinite(minV) || !Number.isFinite(maxV) || minV < 0 || maxV > 9999 || minV >= maxV || maxV - minV < 2) {
    ElMessage.warning('请填写有效的数字范围（0~9999，且跨度至少 3 个数字）')
    return
  }
  let manualBomb: number | null = null
  if (bombMode.value === 'manual') {
    const raw = bombManualInput.value.trim()
    if (!raw || !/^-?\d+$/.test(raw)) {
      ElMessage.warning('请输入有效的炸弹整数')
      return
    }
    manualBomb = Number(raw)
    if (manualBomb < minV || manualBomb > maxV) {
      ElMessage.warning(`炸弹数字必须在 ${minV} ~ ${maxV} 之间`)
      return
    }
  }
  startingNumberBomb.value = true
  try {
    const res = await startNumberBomb({
      device_ids: tgt.device_ids,
      group_ids: tgt.group_ids,
      title: bombTitle.value.trim(),
      min_val: minV,
      max_val: maxV,
      bomb: manualBomb,
      choices_count: bombChoicesCount.value,
      turn_timeout_sec: bombTurnTimeoutSec.value,
      enable_effects: bombEnableEffects.value,
    })
    if (res.ok) {
      currentDetail.value = res
      currentSessionId.value = res.session.id
      activeTab.value = 'number_bomb'
      startAutoRefresh()
      launchDrawerVisible.value = false
      ElMessage.success('数字炸弹已开启')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    startingNumberBomb.value = false
  }
}

/** 一次完整抽取动画：winners 逐个头像轮盘揭晓；skip=true 或点击画面 → 直达最终结果 */
function runPickAnimation(candidates: RandomPickCandidate[], picked: RandomPickCandidate[], opts: { skip?: boolean; title?: string; roundPicked?: RandomPickCandidate[]; sessionId?: number; drawNo?: number; drawId?: string } = {}) {
  const winners = (picked || []).filter(Boolean)
  const pool = (candidates || []).filter(Boolean)
  const allPicked = opts.roundPicked || winners
  const winnerIds = new Set(winners.map(p => p.id))
  const previous = allPicked.filter(p => !winnerIds.has(p.id))
  if (!winners.length || !pool.length) {
    lastPickResult.value = allPicked.length ? allPicked : null
    return
  }

  const gen = ++pickGen
  clearPickTimers()
  pickAnimTitle.value = opts.title || randomPickTitle.value || '随机选人'
  pickAnimDone.value = false
  lastPickResult.value = previous.length ? previous : null // 保留前次结果，新结果揭晓后追加

  let notifiedCount = 0
  const notifyReveal = (count: number) => {
    if (!opts.sessionId || count <= notifiedCount) return
    notifiedCount = count
    revealRandomPick(opts.sessionId, opts.drawNo || 0, count, opts.drawId).catch(() => {
      // A single transient failure should not leave students waiting for the fallback.
      pickSetTimeout(() => {
        if (gen === pickGen) revealRandomPick(opts.sessionId!, opts.drawNo || 0, count, opts.drawId).catch(() => {})
      }, 300)
    })
  }
  const showFinal = () => {
    if (gen !== pickGen) return
    notifyReveal(winners.length)
    pickStageMode.value = 'cards'
    pickWinners.value = winners
    pickAnimDone.value = true
    lastPickResult.value = allPicked
    pickBurst(winners.length > 1 ? 45 : 30)
  }

  // 遮罩点击：结果已出 → 关闭；否则 → 跳过整段动画直达结果，
  // 并通知在线学生端立即打断动画（fire-and-forget，失败不影响本端展示）
  onPickOverlayClickHandler = () => {
    if (gen !== pickGen) return
    if (pickAnimDone.value) { closePickAnim(); return }
    showFinal()
  }

  if (opts.skip) { showFinal(); pickAnimVisible.value = true; return }

  const startReel = (idx: number) => {
    if (gen !== pickGen) return
    pickAnimIndex.value = idx
    pickWinners.value = winners
    pickStageMode.value = 'reel'
    pickReelBlurring.value = true
    const seq = ++pickReelSeq // 本段卷轴的段号；旧段的 transitionend 全部失效

    const dur = PICK_DURS[Math.min(idx, PICK_DURS.length - 1)]
    // Keep the composited strip small regardless of roster size (1000 students → 25 rows).
    const items: RandomPickCandidate[] = []
    for (let c = 0; c < 24; c++) items.push(pool[Math.floor(Math.random() * pool.length)])
    items.push(winners[idx])
    pickReelItems.value = items
    // 归零前先摘掉 transition：防止残留 transition 对 transform 归零补一段
    // "回滚动画"并在结束时误发 transitionend（多人连抽串段/提前揭晓的根因）
    pickStripStyle.value = { transition: 'none', transform: 'translateY(0px)' }
    pickAnimVisible.value = true // Queue the overlay render before waiting for its DOM.

    nextTick(() => {
      if (gen !== pickGen) return
      const el = document.querySelector<HTMLElement>('.pick-strip')
      if (!el) { showFinal(); return }
      // 双 rAF 确保归零先渲染，再挂 transition 起跳
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (gen !== pickGen || seq !== pickReelSeq || pickStageMode.value !== 'reel') return
        pickStripStyle.value = {
          transition: `transform ${dur}ms cubic-bezier(.12,.72,.16,1)`,
          transform: `translateY(-${(items.length - 1) * PICK_REEL_ITEM_H}px)`,
        }
      }))
      pickSetTimeout(() => { if (gen === pickGen) pickReelBlurring.value = false }, dur * 0.55)
      // 兜底：transitionend 在某些环境（节流/后台页）不触发 → 按时长兜底揭晓
      pickSetTimeout(() => {
        if (gen === pickGen && seq === pickReelSeq && pickStageMode.value === 'reel') {
          revealOne(idx)
        }
      }, dur + 300)
    })
  }

  const revealOne = (idx: number) => {
    if (gen !== pickGen || pickStageMode.value !== 'reel') return
    notifyReveal(idx + 1)
    pickStageMode.value = 'cards'
    pickWinners.value = [winners[idx]]
    pickBurst(30)
    lastPickResult.value = [...previous, ...winners.slice(0, idx + 1)]
    pickSetTimeout(() => {
      if (gen !== pickGen) return
      if (idx + 1 >= winners.length) showFinal()
      else startReel(idx + 1)
    }, 1250)
  }

  // 卷轴 transition 结束 → 揭晓当前位。校验段号：只有当前段的 strip 才算数
  //（旧段残留 transition / 归零过渡触发的幽灵事件一律忽略）
  onPickStripTransitionEndHandler = () => {
    if (gen !== pickGen) return
    if (pickStageMode.value !== 'reel') return
    revealOne(pickAnimIndex.value)
  }

  // Prepare the new reel before opening; never render the previous winner cards.
  startReel(0)
}

let onPickOverlayClickHandler: (() => void) | null = null
let onPickStripTransitionEndHandler: (() => void) | null = null

function onPickOverlayClick() { onPickOverlayClickHandler?.() }
function onPickStripTransitionEnd() {
  // 仅 transform 过渡结束才算卷轴到位；归零过渡（transition:none 下不会发）等忽略
  onPickStripTransitionEndHandler?.()
}

function closePickAnim() {
  pickGen++
  clearPickTimers()
  pickAnimVisible.value = false
  pickAnimDone.value = false
  onPickOverlayClickHandler = null
  onPickStripTransitionEndHandler = null
  // 计时器被清后未到期的撒花粒子不会再自删，手动兜底移除
  document.querySelectorAll('.pick-confetti').forEach(el => el.remove())
}

function ensureJudgeOptions(): boolean {
  // 判断题：固定两个选项。若当前不足 2 项或文本被清空，自动修复为「正确/错误」。
  // 返回是否实际做了修复（调用方据此决定是否要清掉已有的 quizCorrect）。
  const opts = quizOptions.value
  const needReset =
    opts.length !== 2 ||
    !opts[0] ||
    !opts[1] ||
    (!(opts[0].text || '').trim() && (!opts[0].images || opts[0].images.length === 0)) ||
    (!(opts[1].text || '').trim() && (!opts[1].images || opts[1].images.length === 0))
  if (needReset) {
    quizOptions.value = [
      { text: '正确', images: [] },
      { text: '错误', images: [] },
    ]
    // 选项长度本就 > 2 的话，原先的正确答案索引可能越界；这里保守兜底，仅裁剪越界项。
    quizCorrect.value = quizCorrect.value.filter(i => i >= 0 && i < 2)
    return true
  }
  return false
}

function onQuizTypeChange(t: 'single' | 'multiple' | 'judge' | any) {
  const type = t as 'single' | 'multiple' | 'judge'
  if (type === 'judge') {
    ensureJudgeOptions()
  } else {
    if (quizOptions.value.length > 6) quizOptions.value = quizOptions.value.slice(0, 6)
    while (quizOptions.value.length < 2) {
      quizOptions.value.push({ text: '', images: [] })
    }
    if (type === 'single' && quizCorrect.value.length > 1) {
      quizCorrect.value = quizCorrect.value.slice(0, 1)
    }
  }
}

// 题型变化时始终同步选项：覆盖 @change 未触发的场景（例如题库导入时直接改 quizType.value）
watch(quizType, (newType) => {
  onQuizTypeChange(newType)
})

function addOption() {
  if (quizOptions.value.length >= 6) return
  quizOptions.value.push({ text: '', images: [] })
}

function removeOption(idx: number) {
  if (quizOptions.value.length <= 2) return
  quizOptions.value.splice(idx, 1)
  // 重算正确答案索引
  quizCorrect.value = quizCorrect.value
    .filter(i => i !== idx)
    .map(i => (i > idx ? i - 1 : i))
}

function toggleCorrect(idx: number, selected: boolean) {
  const set = new Set(quizCorrect.value)
  if (selected) {
    // 单选/判断题：只保留一个正确答案
    if (quizType.value !== 'multiple') set.clear()
    set.add(idx)
  } else {
    set.delete(idx)
  }
  quizCorrect.value = Array.from(set).sort((a, b) => a - b)
}

function openQuizHistory() {
  quizHistoryVisible.value = true
  quizHistoryPage.value = 1
  void reloadQuizHistory(false)
}

async function reloadQuizHistory(resetPage = false) {
  if (resetPage) quizHistoryPage.value = 1
  const token = quizHistoryGuard.next()
  quizHistoryLoading.value = true
  try {
    const r = await listQuizHistory({
      limit: quizHistoryPageSize,
      offset: (quizHistoryPage.value - 1) * quizHistoryPageSize,
      keyword: quizHistoryKeyword.value.trim(),
    })
    if (!quizHistoryGuard.isCurrent(token)) return
    if (r.ok) {
      quizHistoryItems.value = r.items || []
      quizHistoryTotal.value = r.total || 0
    } else {
      quizHistoryItems.value = []
      quizHistoryTotal.value = 0
    }
  } catch {
    // 拦截器已提示
  } finally {
    if (quizHistoryGuard.isCurrent(token)) quizHistoryLoading.value = false
  }
}

function onQuizHistoryPageChange(p: number) {
  quizHistoryPage.value = p
  void reloadQuizHistory(false)
}

function formatHistoryTime(s: string): string {
  if (!s) return '-'
  return s.replace('T', ' ').slice(0, 16)
}

function reuseQuizFromHistory(row: QuizHistoryItem) {
  const t = row.question_type
  if (t !== 'single' && t !== 'multiple' && t !== 'judge') {
    ElMessage.warning('仅支持单选/多选/判断题')
    return
  }
  quizType.value = t
  quizStem.value = row.stem || ''
  quizStemImages.value = Array.isArray(row.stem_images) ? row.stem_images.slice() : []
  const opts = Array.isArray(row.options) ? row.options : []
  if (t === 'judge') {
    if (opts.length === 2) {
      quizOptions.value = opts.map(o => ({
        text: String(o.text || ''),
        images: Array.isArray(o.images) ? o.images.slice() : [],
      }))
    } else {
      quizOptions.value = [
        { text: '正确', images: [] },
        { text: '错误', images: [] },
      ]
    }
  } else {
    quizOptions.value = opts.map(o => ({
      text: String(o.text || ''),
      images: Array.isArray(o.images) ? o.images.slice() : [],
    }))
    while (quizOptions.value.length < 2) quizOptions.value.push({ text: '', images: [] })
  }
  const correct = Array.isArray(row.correct_answer) ? row.correct_answer : []
  quizCorrect.value = correct.filter(i => Number.isInteger(i) && i >= 0 && i < quizOptions.value.length)
  quizAnalysis.value = row.analysis || ''
  quizDuration.value = row.duration_sec && row.duration_sec >= 10 ? row.duration_sec : 120
  quizSourceQuestionId.value = row.source_question_id ?? null
  quizSourceBankId.value = row.source_bank_id ?? null
  activeTab.value = 'quick_quiz'
  quizHistoryVisible.value = false
  ElMessage.success('已载入历史小测，请选择目标后点击「发起小测」')
}

async function doStartQuiz() {
  if (!ensureTargets()) return
  if (!quizStem.value.trim()) {
    ElMessage.warning('请填写题干')
    return
  }
  // 判断题：兜底补齐 正确/错误（防止用户触发了什么边界路径导致选项被清空）
  if (quizType.value === 'judge') {
    ensureJudgeOptions()
  }
  if (quizOptions.value.length < 2) {
    ElMessage.warning('至少需要 2 个选项')
    return
  }
  for (const o of quizOptions.value) {
    if (!o.text.trim()) {
      ElMessage.warning('每个选项需要填写文本')
      return
    }
  }
  if (quizType.value === 'single' && quizCorrect.value.length !== 1) {
    ElMessage.warning('请为单选题指定 1 个正确答案')
    return
  }
  if (quizType.value === 'judge' && quizCorrect.value.length !== 1) {
    ElMessage.warning('请为判断题选择正确答案')
    return
  }
  if (quizType.value === 'multiple' && quizCorrect.value.length < 1) {
    ElMessage.warning('请为多选题至少指定 1 个正确答案')
    return
  }

  const tgt = getDispatchTargets()
  if (!tgt) {
    ElMessage.warning('当前没有可用设备')
    return
  }
  if (tgt.fallback) {
    ElMessage.info(`未选择目标，已自动下发给全部 ${tgt.device_ids.length} 台设备`)
  }
  startingQuiz.value = true
  try {
    const res = await startQuickQuiz({
      device_ids: tgt.device_ids,
      group_ids: tgt.group_ids,
      title: quizTitle.value,
      question_type: quizType.value,
      stem: quizStem.value,
      stem_images: quizStemImages.value,
      options: quizOptions.value,
      correct_answer: quizCorrect.value,
      analysis: quizAnalysis.value,
      source_question_id: quizSourceQuestionId.value,
      source_bank_id: quizSourceBankId.value,
      duration_sec: quizDuration.value,
    })
    if (res.ok) {
      currentDetail.value = res
      currentSessionId.value = res.session.id
      activeTab.value = 'quick_quiz'
      startAutoRefresh()
      launchDrawerVisible.value = false
      ElMessage.success('小测已发起')
    }
  } catch {
    // 已由拦截器提示
  } finally {
    startingQuiz.value = false
  }
}

async function doShowQuizResults() {
  if (!currentSessionId.value) return
  showingQuizResults.value = true
  try {
    const res = await showQuickQuizResults(currentSessionId.value)
    if (res.ok) {
      currentDetail.value = res
      ElMessage.success('结果已公布给学生')
    }
  } catch {
    // 已由拦截器提示
  } finally {
    showingQuizResults.value = false
  }
}

async function doStartRandomPick(newRound = true) {
  if (startingRandomPick.value) return
  stopAutoRefresh()
  const title = randomPickTitle.value
  const skip = !randomPickPlayAnim.value

  // ── 名册抽选：班级名单，无需设备 ──
  if (randomPickPoolMode.value === 'roster') {
    if (!rosterClassNames.value.length) {
      ElMessage.warning('请选择至少一个班级')
      return
    }
    startingRandomPick.value = true
    try {
      const res = await startRandomPick({
        new_round: newRound,
        sync_reveal: true,
        class_names: rosterClassNames.value,
        title,
        pick_count: randomPickCount.value,
        skip_animation: skip
      })
      if (res.ok) {
        currentDetail.value = res
        currentSessionId.value = res.session.id
        activeTab.value = 'random_pick'
        launchDrawerVisible.value = false
        currentPoolKind.value = 'roster'
        pickRoundInfo.value = res.round || null
        if (res.round?.reset) {
          ElMessage.info(`上一轮已抽完全部学生，自动开启第 ${res.round.round_no} 轮`)
        }
        runPickAnimation(res.candidates || [], res.picked || [], { skip, title: res.session.title || title, roundPicked: res.round_picked, sessionId: res.session.id, drawNo: res.draw_no, drawId: res.draw_id })
      }
    } catch {
      // 已由统一 API 拦截器提示错误
    } finally {
      startingRandomPick.value = false
    }
    return
  }

  // ── 设备抽选 ──
  const tgt = getDispatchTargets()
  if (!ensureTargets() || !tgt) return
  if (randomPickMode.value === 'designated' && designatedDeviceIds.value.length === 0) {
    ElMessage.warning('指定模式下请选择至少一个学生')
    return
  }
  startingRandomPick.value = true
  try {
    const res = await startRandomPick({
      new_round: newRound,
      sync_reveal: true,
      device_ids: tgt.device_ids,
      group_ids: tgt.group_ids,
      title,
      pick_count: randomPickCount.value,
      designated_device_ids: randomPickMode.value === 'designated' ? designatedDeviceIds.value : [],
      skip_animation: skip
    })
    if (res.ok) {
      currentDetail.value = res
      currentSessionId.value = res.session.id
      activeTab.value = 'random_pick'
      launchDrawerVisible.value = false
      currentPoolKind.value = 'devices'
      pickRoundInfo.value = res.round || null
      if (res.round?.reset) {
        ElMessage.info(`上一轮已抽完全部学生，自动开启第 ${res.round.round_no} 轮`)
      }
      // 启动动画；lastPickResult 会在动画揭晓时才赋值，防止学生在大屏提前看到结果
      runPickAnimation(res.candidates || [], res.picked || [], {
        skip,
        title: res.session.title || title,
        roundPicked: res.round_picked,
        sessionId: res.session.id,
        drawNo: res.draw_no,
        drawId: res.draw_id
      })
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    startingRandomPick.value = false
  }
}

function addPollOption() {
  if (pollOptions.value.length >= 8) return
  pollOptions.value.push(`选项 ${pollOptions.value.length + 1}`)
}

function removePollOption(idx: number) {
  if (pollOptions.value.length <= 2) return
  pollOptions.value.splice(idx, 1)
}

async function refreshCurrent() {
  if (!currentSessionId.value) {
    currentDetailGuard.invalidate()
    currentLoading.value = false
    return
  }
  const token = currentDetailGuard.next()
  currentLoading.value = true
  const sessionId = currentSessionId.value
  const generation = pickGen
  try {
    const res = await getInteractionDetail(sessionId)
    if (!currentDetailGuard.isCurrent(token) || sessionId !== currentSessionId.value || generation !== pickGen) return
    if (pickAnimVisible.value && !pickAnimDone.value) return
    if (res.ok) {
      currentDetail.value = res
      // 打开历史会话时，若是随机选人需要恢复"选中结果"展示
      if (res.session.type === 'random_pick') {
        pickRoundInfo.value = res.round || null
        const picked = res.picked || []
        lastPickResult.value = picked.length ? picked : null
        // 名册会话（历史回看）：按 extras 恢复 pool 标记，隐藏设备列
        const ex = (res.session as any).extras
        currentPoolKind.value = (ex && typeof ex === 'object' && ex.roster_pick) ? 'roster' : 'devices'
      } else {
        lastPickResult.value = null
      }
      if (res.session.status !== 'active') stopAutoRefresh()
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    if (currentDetailGuard.isCurrent(token)) currentLoading.value = false
  }
}

async function closeCurrent() {
  if (!currentSessionId.value) return
  closingCurrent.value = true
  try {
    const res = await closeInteractionSession(currentSessionId.value, true)
    if (res.ok) {
      currentDetail.value = res
      stopAutoRefresh()
      ElMessage.success('会话已关闭')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    closingCurrent.value = false
  }
}

async function doShowPollResults() {
  if (!canShowPollResults.value) return
  if (!currentSessionId.value) return
  showingPollResults.value = true
  try {
    const res = await showPollResultsToStudents(currentSessionId.value)
    if (res.ok) {
      currentDetail.value = res
      ElMessage.success('已展示投票结果给学生')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    showingPollResults.value = false
  }
}

const route = useRoute()

function applyTabFromRoute() {
  const t = String(route.query.tab || '').trim()
  if (t === 'rollcall' || t === 'quick_answer' || t === 'poll' || t === 'random_pick' || t === 'quick_quiz' || t === 'number_bomb') {
    // 顶栏快捷按钮（如 /interactions?tab=quick_answer）期望直接打开发起抽屉，
    // 而不仅仅是切换默认 tab；否则用户还得在启动器卡片网格里再点一次。
    openLaunch(t)
  }
}

watch(() => route.query.tab, () => applyTabFromRoute())

onMounted(async () => {
  unsubscribeInteractionWs = adminWs.subscribe('classroom_interaction_update', (msg) => {
    const sid = Number(msg?.session_id || 0)
    if (sid > 0 && sid === currentSessionId.value && !currentLoading.value) {
      void refreshCurrent()
    }
  })
  applyTabFromRoute()
  await refreshTargets()
  // 同时刷一次 checkin session，让 auto 模式立刻拿到正确目标集合
  await devicesStore.refreshCheckinSession()
  // 显式应用一次自动选择（watch 是异步刷新，规避首屏渲染竞速）
  if (targetMode.value === 'auto') {
    deviceIds.value = [...autoDeviceIds.value]
    groupIds.value = []
  }
  await loadSessions()
})

onBeforeUnmount(() => {
  unsubscribeInteractionWs?.()
  unsubscribeInteractionWs = null
  stopAutoRefresh()
  closePickAnim() // 递增 pickGen 使旧回调失效 + 清理全部动画计时器
})
</script>

<style lang="scss">
/* 选人动画全屏遮罩（teleport 到 body，不能 scoped） */
.pick-overlay {
  position: fixed;
  inset: 0;
  z-index: 9999;
  background: rgba(8, 10, 14, 0.93);

  display: flex;
  align-items: center;
  justify-content: center;
  animation: pickFadeIn 0.25s ease;
}

@keyframes pickFadeIn {
  from { opacity: 0; }
  to { opacity: 1; }
}

@keyframes pickPopIn {
  0% { transform: scale(0.4); opacity: 0; }
  70% { transform: scale(1.08); }
  100% { transform: scale(1); opacity: 1; }
}

@keyframes pickSpin {
  to { transform: rotate(360deg); }
}

@keyframes pickConfettiFly {
  to { transform: translate(var(--dx), var(--dy)) rotate(var(--rot)); opacity: 0; }
}

.pick-anim-box {
  text-align: center;
  padding: 40px 56px;
  min-width: 420px;
  max-width: 92vw;
  box-sizing: border-box;
}

.pick-anim-title {
  font-size: 24px;
  color: #fff;
  font-weight: bold;
  margin-bottom: 8px;
}

.pick-anim-subtitle {
  font-size: 16px;
  color: #aaa;
  margin-bottom: 28px;

  .pick-anim-hl { color: #ffd45e; font-weight: 700; }
}

.pick-anim-hint {
  margin-top: 14px;
  color: #7a8499;
  font-size: 12px;
}

/* 头像通用（轮盘/揭晓共用） */
.pick-avatar {
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-weight: 700;
  user-select: none;
  flex: none;
  overflow: hidden;
  background: rgba(255, 255, 255, 0.08);

  .pick-avatar-init { text-shadow: 0 1px 2px rgba(0, 0, 0, 0.3); }
}

/* 老虎机卷轴 */
.pick-anim-stage {
  min-height: 190px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.pick-reel {
  width: 230px;
  height: 150px;
  overflow: hidden;
  position: relative;
  border-radius: 18px;
  background: rgba(255, 255, 255, 0.045);
  border: 1px solid rgba(255, 255, 255, 0.13);

  &::before,
  &::after {
    content: '';
    position: absolute;
    left: 0;
    right: 0;
    height: 34px;
    z-index: 2;
    pointer-events: none;
  }
  &::before { top: 0; background: linear-gradient(#0a0c10, transparent); }
  &::after { bottom: 0; background: linear-gradient(transparent, #0a0c10); }
}

.pick-strip {
  will-change: transform;

  backface-visibility: hidden;
}

.pick-reel-item {
  height: 150px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;

  .pick-avatar { width: 78px; height: 78px; font-size: 34px; }
  .pick-reel-name { font-size: 19px; font-weight: 700; color: #e7ecf6; white-space: nowrap; }
}

/* 揭晓卡片：每人一卡，flex 居中，光环包住头像本体 */
.pick-winner-grid {
  display: flex;
  gap: 18px;
  justify-content: center;
  flex-wrap: wrap;
}

.pick-winner-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  animation: pickPopIn 0.55s cubic-bezier(0.2, 1.5, 0.4, 1) both;

  .pick-avatar {
    width: 132px;
    height: 132px;
    font-size: 58px;
    box-shadow: 0 0 0 5px rgba(255, 212, 94, 0.35), 0 0 70px rgba(255, 212, 94, 0.45);
  }
  .pick-winner-name {
    margin-top: 16px;
    font-size: 42px;
    font-weight: 900;
    color: #ffd45e;
    text-shadow: 0 0 40px rgba(255, 212, 94, 0.55), 0 0 80px rgba(255, 212, 94, 0.25);
    white-space: nowrap;
  }
}

/* 多人：小一号卡片阵列，保证一屏放下 */
.pick-winner-grid-multi {
  .pick-winner-card .pick-avatar {
    width: 84px;
    height: 84px;
    font-size: 38px;
    box-shadow: 0 0 0 4px rgba(255, 212, 94, 0.35), 0 0 40px rgba(255, 212, 94, 0.4);
  }
  .pick-winner-card .pick-winner-name { font-size: 20px; margin-top: 10px; }
}

.pick-av-wrap { position: relative; display: inline-block; }

.pick-ring {
  position: absolute;
  inset: -7px;
  border-radius: 50%;
  pointer-events: none;
  background: conic-gradient(from 0deg, transparent 0 72%, rgba(255, 212, 94, 0.95));
  -webkit-mask: radial-gradient(farthest-side, transparent calc(100% - 5px), #000 calc(100% - 4px));
  mask: radial-gradient(farthest-side, transparent calc(100% - 5px), #000 calc(100% - 4px));
  animation: pickSpin 2.2s linear infinite;
}

/* 撒花粒子 */
.pick-confetti {
  position: fixed;
  width: 8px;
  height: 13px;
  z-index: 120;
  pointer-events: none;
  border-radius: 2px;
  animation: pickConfettiFly 0.95s cubic-bezier(0.15, 0.6, 0.4, 1) forwards;
}

@media (max-width: 600px) {
  .pick-anim-box {
    padding: 28px 16px;
    min-width: 0;
    width: 92vw;
  }
  .pick-anim-title { font-size: 20px; }
  .pick-anim-subtitle { font-size: 14px; margin-bottom: 20px; }
  .pick-reel { width: 200px; }
  .pick-winner-card .pick-avatar { width: 100px; height: 100px; font-size: 44px; }
  .pick-winner-card .pick-winner-name { font-size: 30px; }
  .pick-winner-grid-multi .pick-winner-card .pick-avatar { width: 68px; height: 68px; font-size: 30px; }
  .pick-winner-grid-multi .pick-winner-card .pick-winner-name { font-size: 16px; }
}

/* 互动发起 / 历史抽屉（el-drawer teleport 到 body，放非 scoped 确保生效） */
.interaction-drawer {
  background: var(--surface) !important;

  .el-drawer__header {
    margin-bottom: 0;
    padding: 14px 20px;
    border-bottom: 1px solid var(--line);
    color: var(--ink-900);
  }

  .el-drawer__body {
    padding: 16px 20px;
  }

  .el-drawer__footer {
    padding: 12px 20px;
    border-top: 1px solid var(--line);
    background: var(--surface);
  }
}
</style>

<style scoped lang="scss">
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

/* ── 启动器卡片网格 + 最近活动 ───────────────────────── */
.launcher-area {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.launcher-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.launcher-title {
  font-size: 18px;
  font-weight: 700;
  color: var(--ink-900);
  margin: 0;
}

.launcher-sub {
  font-size: 13px;
}

.launcher-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
  gap: 14px;
}

.recent-strip {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.recent-strip-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.recent-strip-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--ink-900);
}

.recent-strip-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.recent-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  cursor: pointer;
  transition: border-color 0.15s ease;

  &:hover {
    border-color: var(--brand);
  }
}

.recent-item-icon {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: var(--brand-soft);
  color: var(--brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.recent-item-body {
  flex: 1;
  min-width: 0;
}

.recent-item-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.recent-item-meta {
  font-size: 11px;
  margin-top: 2px;
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.recent-live-dot {
  color: var(--good);
  font-weight: 600;
}

/* ── 统一活动工作台头部（扁平、大按钮、图标化） ────────── */
.result-card {
  margin-top: 0;
}

.stage-head {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line-soft);
}

.stage-head-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: 1;
  min-width: 0;
}

.stage-back-btn {
  flex-shrink: 0;
  padding: 0 10px;
}

.stage-type-icon {
  width: 40px;
  height: 40px;
  border-radius: 10px;
  background: var(--brand-soft);
  color: var(--brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.stage-title-block {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.stage-meta-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.stage-type-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-500);
}

.result-head-id {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.stage-title {
  font-size: 17px;
  font-weight: 700;
  color: var(--ink-900);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.stage-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  flex-wrap: wrap;
}

.stage-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.stage-action-sep {
  width: 1px;
  height: 22px;
  background: var(--line);
  margin: 0 2px;
}

.award-star-ico {
  color: var(--warn);
  margin-right: 4px;
}

/* ── 通用扁平工作区模块 ────────────────────────────────── */
.stage-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.flat-panel {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-md);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.flat-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.flat-panel-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--ink-900);
}

.panel-search {
  width: 220px;
  max-width: 100%;
}

.stat-trio {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.stat-tile {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-md);
  padding: 14px 16px;
}

.stat-tile-val {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--ink-900);
  font-variant-numeric: tabular-nums;

  &.is-good { color: var(--good); }
  &.is-bad { color: var(--bad); }
  &.is-brand { color: var(--brand); }
}

.stat-den {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-400);
  margin-left: 2px;
}

.stat-tile-lab {
  font-size: 12px;
  color: var(--ink-500);
  margin-top: 4px;
}

/* 点名：缺勤置顶提示 */
.absent-spotlight {
  background: var(--bad-soft);
  border: 1px solid color-mix(in srgb, var(--bad) 26%, transparent);
  border-radius: var(--radius-md);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.absent-spot-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  font-weight: 700;
  color: var(--bad);
}

.absent-spot-sub {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-500);
}

.absent-spot-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.absent-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
}

.online-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-600);
}

.online-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ink-300);
  flex-shrink: 0;

  &.is-on {
    background: var(--good);
  }
}

/* 随堂小测：左右分栏讲评工作台 */
.quiz-layout {
  display: grid;
  grid-template-columns: minmax(0, 1.3fr) minmax(300px, 1fr);
  gap: 16px;
  align-items: start;
}

.quiz-side {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.quiz-ans-val {
  font-weight: 600;
  color: var(--ink-900);
}

/* 随机选人：扁平抽签舞台 + 控制坞 */
.pick-stage {
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 24px 20px 20px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 18px;
  text-align: center;
}

.pick-stage-meta {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}

.pick-round-badge {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-700);
  padding: 3px 10px;
  border-radius: 6px;
  background: var(--surface);
  border: 1px solid var(--line);
  font-variant-numeric: tabular-nums;
}

.pick-winners-wrap {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}

.pick-winners-hint {
  font-size: 12px;
}

.pick-hero-grid {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 14px;
  width: 100%;
}

.pick-hero-card {
  min-width: 168px;
  padding: 18px 20px 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  transition: border-color 0.15s ease;

  &:hover {
    border-color: var(--brand);
  }
}

.pick-avatar-lg {
  width: 64px;
  height: 64px;
  font-size: 26px;
}

.pick-hero-name {
  font-size: 20px;
  font-weight: 700;
  color: var(--ink-900);
  line-height: 1.2;
}

.pick-hero-award {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--ink-500);
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--surface-2);
}

.pick-empty {
  padding: 20px 0;
  font-size: 14px;
}

.pick-dock {
  width: 100%;
  max-width: 720px;
  padding-top: 16px;
  border-top: 1px solid var(--line-soft);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
}

.pick-dock-controls {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 20px;
  flex-wrap: wrap;
}

.pick-ctrl-item {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.pick-ctrl-label {
  font-size: 13px;
  color: var(--ink-600);
  font-weight: 500;
}

.pick-dock-cta {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
}

.pick-cta-btn {
  min-width: 220px;
}

.pick-round-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line-soft);
}

.pick-round-bar-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

/* ── 历史抽屉 ─────────────────────────────────────────── */
.history-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.history-filter-type {
  width: 130px;
}
.history-filter-class {
  width: 160px;
}
.history-filter-student {
  width: 160px;
}
.history-pagination {
  margin-top: 12px;
  justify-content: flex-end;
}

.row {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}

.muted {
  color: var(--text-muted);
  font-size: 12px;
}

.hint {
  margin-top: 10px;
  color: var(--text-muted);
  font-size: 12px;
}

.poll-options {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* 课堂互动快捷加分对话框 */
.award-empty {
  padding: 28px 0;
  text-align: center;
  color: var(--el-text-color-secondary);
}

.award-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.award-label {
  width: 64px;
  flex-shrink: 0;
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.award-list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 2px 0 8px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.award-list {
  max-height: 280px;
  overflow-y: auto;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 4px;
}

.award-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 4px;

  &:hover {
    background: var(--el-fill-color-light);
  }

  &.is-disabled .award-name {
    color: var(--el-text-color-disabled);
  }
}

.award-name {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.poll-option-row {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.poll-opt-letter {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--el-fill-color);
  font-weight: 700;
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.poll-templates {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.poll-tpl-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-right: 4px;
}

.poll-tpl-hint {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  margin-left: 4px;
}

.duration-presets {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.form-row-with-action {
  display: flex;
  gap: 8px;
  align-items: center;
}
.form-row-with-action :deep(.el-input) {
  flex: 1;
}

.winner {
  margin-bottom: 10px;

  .label {
    color: var(--text-muted);
    margin-right: 6px;
  }
}

.pick-toolbar {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  margin-bottom: 4px;

  .pick-toolbar-round { font-size: 12px; }
}

.pick-round-info {
  margin-top: 10px;
  font-size: 13px;
  color: var(--el-color-primary);
}

.pick-anim-switch-hint {
  font-size: 12px;
  line-height: 1.6;
  margin-top: 4px;
}

.pick-result {
  margin-top: 12px;
  padding: 16px;
  background: var(--el-fill-color-lighter, #fafafa);
  border-radius: 8px;
  text-align: center;

  .pick-result-title {
    font-size: 14px;
    color: var(--text-muted);
    margin-bottom: 12px;
  }

  .pick-result-names {
    display: flex;
    gap: 10px;
    justify-content: center;
    flex-wrap: wrap;
  }

  .pick-tag {
    font-size: 16px;
    padding: 8px 20px;
  }
}

/* 选中结果 chip / 表格行学生：头像 + 姓名，点击加分 */
.pick-winner-chip {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 16px 6px 6px;
  border-radius: 22px;
  background: var(--el-fill-color-light, #f0f0f0);
  border: 1px solid var(--el-border-color-light, #ddd);
  cursor: pointer;
  transition: all 0.15s;

  &:hover {
    border-color: var(--el-color-primary);
    box-shadow: 0 0 0 2px var(--el-color-primary-light-8);
  }

  .pick-winner-chip-name {
    font-size: 15px;
    font-weight: 600;
    color: var(--el-text-color-primary);
    white-space: nowrap;
  }
}

.pick-avatar-sm {
  width: 34px;
  height: 34px;
  font-size: 15px;
}

.pick-row-student {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  padding: 2px 8px 2px 2px;
  border-radius: 8px;
  transition: background 0.15s;

  &:hover { background: var(--el-fill-color-light, #f0f0f0); }
}

/* 加分列表：预选学生高亮 */
.award-item.is-preselect {
  background: var(--el-color-primary-light-9, #f0f2ff);
}

.quiz-img-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: flex-start;
}

.quiz-img-row-sm {
  margin-top: 6px;
}

.quiz-img-chip {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: center;
  padding: 4px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
}

.quiz-img-thumb {
  max-width: 160px;
  max-height: 120px;
  border-radius: 4px;
  object-fit: contain;
}

.quiz-img-thumb-sm {
  max-width: 100px;
  max-height: 80px;
  border-radius: 4px;
  object-fit: contain;
}

.quiz-history-toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.quiz-history-keyword {
  width: 280px;
  max-width: 100%;
}

.quiz-history-title {
  font-weight: 600;
  font-size: 13px;
}

.quiz-history-stem {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.quiz-history-pager {
  margin-top: 12px;
  display: flex;
  justify-content: flex-end;
}

.quiz-options {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.quiz-option-row {
  padding: 10px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.quiz-option-head {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
}

.quiz-letter {
  display: inline-flex;
  width: 26px;
  height: 26px;
  border-radius: 6px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-700);
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 12px;
  flex-shrink: 0;

  &.is-correct {
    background: var(--good-soft);
    border-color: color-mix(in srgb, var(--good) 40%, transparent);
    color: var(--good);
  }

  &.is-trap {
    background: var(--bad-soft);
    border-color: color-mix(in srgb, var(--bad) 35%, transparent);
    color: var(--bad);
  }
}

.quiz-detail-stem {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink-900);
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.quiz-options-view {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.quiz-option-view {
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--surface);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quiz-option-view.is-correct {
  border-color: color-mix(in srgb, var(--good) 55%, var(--line));
}

.quiz-option-view.is-trap {
  border-color: color-mix(in srgb, var(--bad) 45%, var(--line));
}

.quiz-option-head-view {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}

.quiz-opt-text {
  font-size: 14px;
  color: var(--ink-900);
  flex: 1;
  min-width: 120px;
}

.quiz-opt-count {
  cursor: help;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-700);
  font-variant-numeric: tabular-nums;
}

.quiz-analysis {
  padding: 10px 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 3px solid var(--brand);
  border-radius: 6px;
  font-size: 13px;
  color: var(--ink-700);
  line-height: 1.6;
}

.quiz-analysis-label {
  font-weight: 700;
  color: var(--ink-900);
}

@media (max-width: 900px) {
  .interactions {
    :deep(.el-row) {
      margin-left: 0 !important;
      margin-right: 0 !important;
    }
    :deep(.el-col) {
      padding-left: 0 !important;
      padding-right: 0 !important;
    }
  }

  .card-header {
    flex-direction: column;
    align-items: flex-start;

    .row {
      width: 100%;
      justify-content: flex-start;
    }
  }

  .poll-option-row {
    flex-direction: row;

    .el-input {
      flex: 1;
      min-width: 0;
    }
  }

  /* Let wide tables scroll horizontally instead of breaking the card */
  :deep(.el-table) {
    font-size: 12px;
  }

  .pick-result {
    padding: 12px;

    .pick-tag {
      font-size: 14px;
      padding: 6px 14px;
    }
  }

  .quiz-option-row {
    padding: 8px;
  }
}

@media (max-width: 960px) {
  .recent-strip-grid {
    grid-template-columns: 1fr;
  }
  .quiz-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .launcher-grid {
    grid-template-columns: 1fr;
    gap: 12px;
  }
  .launcher-title {
    font-size: 17px;
  }
  .stat-trio {
    grid-template-columns: 1fr;
  }
  .stage-head {
    gap: 12px;
  }
  .stage-head-left {
    flex: 1 1 100%;
  }
  .stage-title {
    font-size: 15px;
    white-space: normal;
  }
  .stage-actions {
    width: 100%;
    justify-content: flex-start;
  }
  .stage-action-sep {
    display: none;
  }
  .pick-stage {
    padding: 16px 12px;
  }
  .pick-cta-btn {
    min-width: 0;
    width: 100%;
  }
  .panel-search {
    width: 100%;
  }

  /* Drawer 内的 Tabs：标签可滚动避免挤压 */
  :deep(.el-drawer__body) {
    padding: 12px 14px;
  }
  :deep(.el-tabs__nav-wrap) {
    overflow-x: auto;
  }

  /* 表单行：在窄屏垂直排列 */
  .form-row-with-action {
    flex-wrap: wrap;
  }
  .form-row-with-action :deep(.el-input) {
    flex: 1 1 100%;
  }

  .duration-presets {
    gap: 6px;
  }
  .duration-presets :deep(.el-input-number) {
    margin-left: 0 !important;
    width: 100%;
  }

  /* 投票模板按钮换行 */
  .poll-templates :deep(.el-button + .el-button) {
    margin-left: 0;
  }

  /* 投票选项行：小屏挤压时让输入与按钮换行 */
  .poll-option-row {
    flex-wrap: wrap;
    gap: 6px;
  }
  .poll-option-row :deep(.el-input) {
    flex: 1 1 100%;
    order: -1;
  }

  /* 加分对话框：标签与控件垂直堆叠 */
  .award-row {
    flex-wrap: wrap;
    align-items: flex-start;
  }
  .award-label {
    width: 100%;
  }
  .award-row :deep(.el-radio-group) {
    width: 100%;
    flex-wrap: wrap;
  }
  .award-row :deep(.el-input-number) {
    margin-left: 0 !important;
    width: 100%;
  }
  .award-list-head {
    flex-wrap: wrap;
    gap: 6px;
  }

  /* 小测历史工具栏 */
  .quiz-history-toolbar {
    gap: 6px;
  }
  .quiz-history-keyword {
    width: 100%;
    flex: 1 1 100%;
  }

  /* 历史抽屉工具条 */
  .history-toolbar {
    flex-wrap: wrap;
  }
  .history-filter-type,
  .history-filter-class,
  .history-filter-student {
    flex: 1 1 45%;
    width: auto;
  }

  /* 小测选项行 head 在窄屏自然换行（已 flex-wrap） */
  .quiz-option-head :deep(.el-button) {
    margin-left: auto;
  }

  .drawer-type-tabs {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .drawer-foot {
    flex-direction: column;
    align-items: stretch;
  }
  .drawer-foot-actions {
    justify-content: flex-end;
  }
}

/* ── 随机选人：内联指定选人条与名单操作 ───────────────── */
.pick-designated-bar {
  width: 100%;
  max-width: 560px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.pick-designated-select {
  width: 100%;
}

.pick-designated-tip {
  font-size: 12px;
}

.pick-row-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
}

/* ── 发起配置抽屉 & 历史抽屉扁平化样式 ────────────────── */
.drawer-hd {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-width: 0;
}

.drawer-hd-icon {
  width: 36px;
  height: 36px;
  border-radius: 9px;
  background: var(--brand-soft);
  color: var(--brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.drawer-hd-text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.drawer-hd-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--ink-900);
  line-height: 1.2;
}

.drawer-hd-sub {
  font-size: 12px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.drawer-type-tabs {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 6px;
  padding: 4px;
  margin-bottom: 16px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

.drawer-type-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 34px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--ink-600);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;

  &:hover {
    color: var(--ink-900);
    background: var(--surface);
  }

  &.is-active {
    background: var(--surface);
    border-color: var(--line);
    color: var(--brand);
    font-weight: 600;
  }
}

.drawer-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.drawer-section {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;

  :deep(.el-form-item) {
    margin-bottom: 12px;
  }

  :deep(.el-form-item.no-mb) {
    margin-bottom: 0;
  }

  :deep(.el-form-item__label) {
    font-size: 13px;
    font-weight: 600;
    padding-bottom: 4px;
  }
}

.drawer-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.drawer-section-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--ink-900);
}

.drawer-quick-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

.drawer-switch-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.drawer-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;

  &.is-end {
    justify-content: flex-end;
  }
}

.drawer-foot-info {
  font-size: 12px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drawer-foot-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

/* 历史抽屉扁平列表 */
.history-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 14px;
}

.history-empty {
  text-align: center;
  padding: 40px 0;
  font-size: 13px;
}

.history-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  cursor: pointer;
  transition: border-color 0.15s ease;

  &:hover {
    border-color: var(--brand);
  }
}

.history-item-icon {
  width: 36px;
  height: 36px;
  border-radius: 9px;
  background: var(--brand-soft);
  color: var(--brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.history-item-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.history-item-top {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.history-item-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-900);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.history-item-meta {
  font-size: 12px;
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.history-item-actions {
  flex-shrink: 0;
}

.mobile-list-scroll {
  max-height: 440px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
}

.quiz-history-card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}

.nb-form-row {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}
</style>
