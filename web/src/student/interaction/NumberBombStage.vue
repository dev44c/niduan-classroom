<template>
  <section
    ref="stageRef"
    class="nb-stage"
    :class="[
      `scheme-${colorScheme}`,
      `danger-${dangerLevel}`,
      {
        'is-exploded': Boolean(session.exploded),
        'is-my-turn': Boolean(session.is_my_turn && !isEnded),
        'shake-boom': boomShaking,
      },
    ]"
    data-testid="number-bomb-stage"
  >
    <!-- Canvas 2D 物理粒子与冲击波覆盖层 -->
    <canvas ref="fxCanvasRef" class="nb-fx-canvas" aria-hidden="true" />

    <!-- 无遮挡回合切换瞬时播报浮章 -->
    <div
      class="nb-turn-cue"
      :class="[`tone-${turnCueTone}`, { 'is-visible': turnCueVisible }]"
      data-testid="nb-turn-cue"
      aria-live="polite"
    >
      <svg
        v-if="turnCueTone === 'mine'"
        width="14"
        height="14"
        viewBox="0 0 20 20"
        fill="none"
        aria-hidden="true"
      >
        <path d="M1.8 5.4H6.2M13.8 5.4H18.2" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" />
        <path d="M9.6 10.6L5.8 7.5C5.2 5.4 6.4 3.4 8.5 2.8L9.6 8.2Z" fill="currentColor" />
        <path d="M10.4 10.6L14.2 7.5C14.8 5.4 13.6 3.4 11.5 2.8L10.4 8.2Z" fill="currentColor" />
        <path
          d="M4.6 17C5.1 13.3 6.9 11.5 10 10.4C13.1 11.5 14.9 13.3 15.4 17"
          stroke="currentColor"
          stroke-width="2.2"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
        <circle cx="10" cy="10.4" r="1.45" fill="#059669" />
      </svg>
      <svg
        v-else-if="turnCueTone === 'trap'"
        width="14"
        height="14"
        viewBox="0 0 16 16"
        fill="none"
        aria-hidden="true"
      >
        <circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.5" />
        <path d="M8 1V3.2M8 12.8V15M1 8H3.2M12.8 8H15" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        <circle cx="8" cy="8" r="2" fill="currentColor" />
      </svg>
      <svg
        v-else
        width="14"
        height="14"
        viewBox="0 0 16 16"
        fill="none"
        aria-hidden="true"
      >
        <path
          d="M1.6 8C3.2 5.1 5.4 3.8 8 3.8C10.6 3.8 12.8 5.1 14.4 8C12.8 10.9 10.6 12.2 8 12.2C5.4 12.2 3.2 10.9 1.6 8Z"
          stroke="currentColor"
          stroke-width="1.45"
        />
        <circle cx="8" cy="8" r="2" fill="currentColor" />
      </svg>
      <span>{{ turnCueText }}</span>
    </div>

    <!-- 顶部极简指挥条：轮次刻度 + 课堂任务 + 手绘音效开关 -->
    <div class="nb-topbar">
      <div class="nb-round-chips">
        <span class="nb-round-mono" data-testid="nb-round-badge">
          R{{ session.round_no || 1 }} · STEP {{ session.turn_no || 1 }}
        </span>
        <span v-if="session.title" class="nb-mission" :title="session.title">{{ session.title }}</span>
      </div>

      <button
        type="button"
        class="nb-sound-btn"
        :class="{ 'is-muted': muted }"
        data-testid="nb-mute-btn"
        :title="muted ? '开启音效' : '静音'"
        @click="muted = !muted"
      >
        <svg v-if="muted" width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M2.5 6.2H5.2L8.8 3.2V12.8L5.2 9.8H2.5V6.2Z"
            stroke="currentColor"
            stroke-width="1.45"
            stroke-linejoin="round"
          />
          <path d="M11 5.8L14.6 10.2M14.6 5.8L11 10.2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
        <svg v-else width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M2.5 6.2H5.2L8.8 3.2V12.8L5.2 9.8H2.5V6.2Z"
            stroke="currentColor"
            stroke-width="1.45"
            stroke-linejoin="round"
          />
          <path d="M11 5.7C11.9 6.4 12.4 7.2 12.4 8C12.4 8.8 11.9 9.6 11 10.3" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" />
          <path d="M12.8 3.9C14.1 5 14.8 6.4 14.8 8C14.8 9.6 14.1 11 12.8 12.1" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" />
        </svg>
        <span>{{ muted ? '已静音' : '音效已开' }}</span>
      </button>
    </div>

    <!-- 1. 引爆结算视图 -->
    <div v-if="session.exploded" class="nb-boom-panel" data-testid="nb-boom-card">
      <div class="nb-boom-emblem">
        <svg width="104" height="104" viewBox="0 0 104 104" fill="none" aria-hidden="true">
          <circle
            class="nb-boom-outer-ring"
            cx="52"
            cy="52"
            r="48"
            stroke="#ef4444"
            stroke-width="1.5"
            stroke-dasharray="6 5"
            opacity="0.55"
          />
          <path
            d="M52 4L61.2 26.8L85.4 16.8L75.4 41L99 52L75.4 63L85.4 87.2L61.2 77.2L52 100L42.8 77.2L18.6 87.2L28.6 63L5 52L28.6 41L18.6 16.8L42.8 26.8L52 4Z"
            fill="#ef4444"
            fill-opacity="0.18"
            stroke="#ef4444"
            stroke-width="1.8"
            stroke-linejoin="round"
          />
          <path
            d="M52 16L58.8 33.4L77 27L69.8 44.6L87 52L69.8 59.4L77 77L58.8 70.6L52 88L45.2 70.6L27 77L34.2 59.4L17 52L34.2 44.6L27 27L45.2 33.4L52 16Z"
            fill="#dc2626"
          />
          <circle cx="52" cy="52" r="24" fill="#991b1b" stroke="#fecaca" stroke-width="2" />
          <path
            d="M35 37L43 44M69 37L61 44M35 67L43 60M69 67L61 60"
            stroke="#fca5a5"
            stroke-width="1.6"
            stroke-linecap="round"
            opacity="0.7"
          />
        </svg>
        <span class="nb-boom-num-overlay" data-testid="nb-range-text">{{ session.exploded_number ?? session.bomb ?? '?' }}</span>
      </div>
      <h2 class="nb-boom-title">
        {{ iExploded ? '你踩中了数字炸弹' : `${session.exploded_name || '同学'} 踩中了数字炸弹` }}
      </h2>
      <p class="nb-boom-desc">
        第 <strong>{{ session.round_no || 1 }}</strong> 轮 · 共经历 <strong>{{ session.turn_no || 1 }}</strong> 步 · 炸弹数字
        <strong>{{ session.exploded_number ?? session.bomb }}</strong>
      </p>
      <div v-if="session.title" class="nb-boom-task-card">
        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M3.2 2.2V14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
          <path
            d="M3.2 2.8H12.8L10.7 6L12.8 9.2H3.2"
            fill="currentColor"
            fill-opacity="0.2"
            stroke="currentColor"
            stroke-width="1.45"
            stroke-linejoin="round"
          />
        </svg>
        <span>{{ session.title }}</span>
      </div>
    </div>

    <!-- 2. 教师提前结束视图 -->
    <div v-else-if="isEnded" class="nb-closed-panel" data-testid="nb-closed-card">
      <svg width="72" height="72" viewBox="0 0 72 72" fill="none" aria-hidden="true">
        <circle cx="36" cy="36" r="30" stroke="var(--nb-safe-border)" stroke-width="1.5" stroke-dasharray="5 4" />
        <path
          d="M36 12L56 20.5V36C56 48.2 47.4 57.6 36 61C24.6 57.6 16 48.2 16 36V20.5L36 12Z"
          fill="var(--nb-safe-bg)"
          stroke="var(--nb-safe-strong)"
          stroke-width="2.2"
          stroke-linejoin="round"
        />
        <path
          d="M27.5 36.2L33.6 42.2L45.5 29.8"
          stroke="var(--nb-safe)"
          stroke-width="3.2"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
      <h2 class="nb-closed-title">本局拆弹已由老师提前结束</h2>
      <p class="nb-closed-sub">本局隐藏的炸弹数字已揭晓</p>
      <div v-if="session.bomb != null" class="nb-closed-reveal" data-testid="nb-range-text">
        炸弹数字：{{ session.bomb }}
      </div>
    </div>

    <!-- 3. 进行中：精密游标区间仪 + 强反差行动栏 + 实/虚线键帽托盘 -->
    <template v-else>
      <!-- 区域 A：精密游标区间仪（无顶部彩条） -->
      <div class="nb-caliper-panel" data-testid="nb-range-card">
        <div class="nb-caliper-meta">
          <span class="nb-caliper-label">存活安全区间</span>
          <span class="nb-danger-pill">
            <span class="nb-danger-dot" />
            {{ dangerLabel }}
          </span>
        </div>

        <div class="nb-caliper-hero" data-testid="nb-range-text">
          <div class="nb-bound-col is-low">
            <span class="nb-bound-cap">下界 MIN</span>
            <span class="nb-bound-num" :class="{ 'flash-shift': shiftSide === 'low' }">{{ lowVal }}</span>
            <span class="nb-bound-sub" :class="{ 'is-trimmed': lowVal > minVal }">{{ lowSubnote }}</span>
          </div>

          <div class="nb-bomb-core-slot" aria-hidden="true">
            <svg class="nb-bomb-svg" viewBox="0 0 68 68" fill="none">
              <g v-if="dangerLevel === 'critical' || Boolean(session.is_final_trap)" class="nb-trap-reticle">
                <circle cx="34" cy="40" r="24" :stroke="bombVisual.core" stroke-width="1.35" stroke-dasharray="4 4" opacity="0.85" />
                <path d="M34 13V17M34 63V67M7 40H11M57 40H61" :stroke="bombVisual.core" stroke-width="1.8" stroke-linecap="round" />
              </g>
              <circle
                v-else
                cx="34"
                cy="40"
                r="23"
                :stroke="bombVisual.core"
                stroke-width="1.1"
                stroke-dasharray="2 4"
                opacity="0.4"
              />
              <g class="nb-bomb-body">
                <path d="M39 20C41.5 14 45.8 11.8 50.5 13.8" stroke="#94a3b8" stroke-width="3.2" stroke-linecap="round" />
                <path
                  d="M39 20C41.5 14 45.8 11.8 50.5 13.8"
                  :stroke="bombVisual.spark"
                  stroke-width="1.4"
                  stroke-dasharray="2.5 2.5"
                  stroke-linecap="round"
                />
                <rect x="28.5" y="17.5" width="11" height="5.5" rx="2" :fill="bombVisual.rim" :stroke="bombVisual.body" stroke-width="1" />
                <circle cx="34" cy="40" r="18.5" :fill="bombVisual.body" :stroke="bombVisual.rim" stroke-width="2" />
                <path d="M22.5 32.5C24.4 27.6 28.7 24.8 34 24.8" stroke="rgba(255,255,255,0.22)" stroke-width="2.4" stroke-linecap="round" />
                <circle cx="34" cy="26.2" r="1.1" fill="#64748b" />
                <circle cx="34" cy="53.8" r="1.1" fill="#64748b" />
                <circle cx="20.2" cy="40" r="1.1" fill="#64748b" />
                <circle cx="47.8" cy="40" r="1.1" fill="#64748b" />
                <g class="nb-bomb-core-pulse">
                  <circle cx="34" cy="40" r="10.2" :fill="bombVisual.core" fill-opacity="0.22" :stroke="bombVisual.core" stroke-width="1.6" />
                  <circle cx="34" cy="40" r="5.6" :fill="bombVisual.core" />
                  <circle cx="32.2" cy="38.2" r="1.7" fill="#ffffff" fill-opacity="0.82" />
                </g>
              </g>
              <g class="nb-bomb-spark">
                <path
                  d="M51 7L52.4 11.4L57 10.6L53.8 14L56.8 17.6L52.2 16.4L50.8 20.6L49.4 16.2L45 16.8L48.2 13.6L45.4 10.2L49.6 11.2L51 7Z"
                  :fill="bombVisual.spark"
                />
                <circle cx="51" cy="13.8" r="2.2" :fill="bombVisual.sparkInner" />
              </g>
            </svg>
          </div>

          <div class="nb-bound-col is-high">
            <span class="nb-bound-cap">上界 MAX</span>
            <span class="nb-bound-num" :class="{ 'flash-shift': shiftSide === 'high' }">{{ highVal }}</span>
            <span class="nb-bound-sub" :class="{ 'is-trimmed': highVal < maxVal }">{{ highSubnote }}</span>
          </div>
        </div>

        <!-- 精密三层游标数轴 -->
        <div class="nb-ruler-wrap">
          <div class="nb-ruler-pin-lane" :class="{ 'is-aiming': hoveredChoice !== null }">
            <span
              v-if="lastPinPct !== null && session.last_move"
              class="nb-ruler-pin-tag is-last"
              :style="{ left: `${clampPinPct(lastPinPct)}%` }"
            >
              上步 {{ session.last_move.number }}
            </span>
            <span v-else class="nb-ruler-pin-idle">悬停下方键帽可在数轴预览落点</span>

            <span
              class="nb-ruler-pin-tag is-hover"
              :class="{ visible: hoveredChoice !== null }"
              :style="{ left: `${clampPinPct(hoveredPct)}%` }"
            >
              {{ session.is_final_trap ? `必爆 ${hoveredChoice ?? ''}` : `落点 ${hoveredChoice ?? ''}` }}
            </span>
          </div>

          <div class="nb-ruler-track" aria-hidden="true">
            <div
              class="nb-ruler-active"
              :style="{ left: `${safeLeftPct}%`, width: `${safeWidthPct}%` }"
            >
              <span class="nb-ruler-jaw top-left">
                <svg width="8" height="6" viewBox="0 0 8 6" fill="none"><path d="M4 6L0.5 0.5H7.5L4 6Z" fill="currentColor" /></svg>
              </span>
              <span class="nb-ruler-jaw top-right">
                <svg width="8" height="6" viewBox="0 0 8 6" fill="none"><path d="M4 6L0.5 0.5H7.5L4 6Z" fill="currentColor" /></svg>
              </span>
              <span class="nb-ruler-jaw bot-left">
                <svg width="8" height="6" viewBox="0 0 8 6" fill="none"><path d="M4 6L0.5 0.5H7.5L4 6Z" fill="currentColor" /></svg>
              </span>
              <span class="nb-ruler-jaw bot-right">
                <svg width="8" height="6" viewBox="0 0 8 6" fill="none"><path d="M4 6L0.5 0.5H7.5L4 6Z" fill="currentColor" /></svg>
              </span>
            </div>

            <div
              v-for="mv in priorSafeMoves"
              :key="`hist-${mv.turn_no}`"
              class="nb-ruler-hist-dot"
              :style="{ left: `${pctOf(mv.number)}%` }"
              :title="`#${mv.turn_no} ${mv.name}: ${mv.number}`"
            />

            <div
              v-for="num in choiceList"
              :key="`tick-${num}`"
              class="nb-ruler-choice-tick"
              :class="{ 'is-aimed': hoveredChoice === num }"
              :style="{ left: `${pctOf(num)}%` }"
            />

            <div
              v-if="lastPinPct !== null && session.last_move"
              class="nb-ruler-last-pin"
              :style="{ left: `${lastPinPct}%` }"
              :title="`上一步：${session.last_move.name} 选 ${session.last_move.number}`"
            />

            <div
              class="nb-ruler-aim-line"
              :class="{ visible: hoveredChoice !== null }"
              :style="{ left: `${hoveredPct}%` }"
            />
          </div>

          <svg class="nb-ruler-ticks-svg" aria-hidden="true">
            <line
              v-for="tk in rulerTicks"
              :key="tk.idx"
              :x1="`${tk.xPct}%`"
              y1="0"
              :x2="`${tk.xPct}%`"
              :y2="tk.h"
              :stroke="tk.inActive ? 'var(--nb-active-strong)' : 'var(--nb-line-strong)'"
              :stroke-opacity="tk.opacity"
              :stroke-width="tk.width"
            />
          </svg>

          <div class="nb-ruler-scale-nums" aria-hidden="true">
            <span
              v-for="anc in scaleAnchors"
              :key="anc.idx"
              class="nb-ruler-scale-num"
              :class="[anc.cls, { 'in-range': anc.inActive }]"
              :style="anc.style"
            >
              {{ anc.val }}
            </span>
          </div>

          <div class="nb-ruler-footer">
            <span class="nb-ruler-stat">已排除 <b>{{ eliminatedCount }}</b> 格 ({{ eliminatedPct }}%)</span>
            <span class="nb-ruler-stat">存活 <b>[{{ lowVal }}, {{ highVal }}]</b> · 剩 <b class="accent">{{ remainingCount }}</b> 格</span>
            <span class="nb-ruler-stat">中雷率 <b class="accent">{{ hitRateText }}</b></span>
          </div>
        </div>

        <div v-if="session.is_final_trap" class="nb-final-trap" data-testid="nb-final-trap">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.5" />
            <path d="M8 1V3.2M8 12.8V15M1 8H3.2M12.8 8H15" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
            <circle cx="8" cy="8" r="2" fill="currentColor" />
          </svg>
          <span>绝杀收口：区间仅剩最后 1 个数字，点击必将引爆</span>
        </div>
      </div>

      <!-- 区域 B：当前拆弹人 + 头像环形倒计时（轮到我 vs 观战中强反差） -->
      <div
        class="nb-turn-bar"
        :class="{
          'is-mine': Boolean(session.is_my_turn),
          'is-watch': !session.is_my_turn,
          'is-urgent': isUrgent,
          'flash-turn': mineSweepActive,
        }"
        data-testid="nb-turn-card"
      >
        <div class="nb-avatar-ring-wrap">
          <span v-if="session.is_my_turn" class="nb-avatar-beacon" aria-hidden="true" />
          <svg class="nb-avatar-timer-svg" viewBox="0 0 48 48" aria-hidden="true">
            <circle class="nb-avatar-timer-track" cx="24" cy="24" r="21" />
            <circle
              class="nb-avatar-timer-fill"
              cx="24"
              cy="24"
              r="21"
              :stroke-dasharray="TIMER_CIRC.toFixed(2)"
              :stroke-dashoffset="timerDashOffset.toFixed(2)"
            />
          </svg>
          <img
            v-if="currentAvatarUrl && !brokenAvatars.has(currentAvatarUrl)"
            :src="currentAvatarUrl"
            :alt="session.current_name || ''"
            class="nb-avatar-disc nb-avatar-img"
            @error="markBroken(currentAvatarUrl)"
          />
          <span
            v-else
            class="nb-avatar-disc"
            :style="{ background: fallbackColor(session.current_name || '') }"
          >
            {{ initialChar(session.current_name || '') }}
          </span>
        </div>

        <div class="nb-turn-info">
          <div class="nb-turn-headline">
            <span v-if="session.is_my_turn" class="nb-role-tag mine" data-testid="nb-my-turn-badge">
              <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                <path d="M1.8 5.4H6.2M13.8 5.4H18.2" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" />
                <path d="M9.6 10.6L5.8 7.5C5.2 5.4 6.4 3.4 8.5 2.8L9.6 8.2Z" fill="currentColor" />
                <path d="M10.4 10.6L14.2 7.5C14.8 5.4 13.6 3.4 11.5 2.8L10.4 8.2Z" fill="currentColor" />
                <path
                  d="M4.6 17C5.1 13.3 6.9 11.5 10 10.4C13.1 11.5 14.9 13.3 15.4 17"
                  stroke="currentColor"
                  stroke-width="2.2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
                <circle cx="10" cy="10.4" r="1.45" fill="var(--nb-turn-strong)" />
              </svg>
              轮到你拆弹
            </span>
            <span v-else class="nb-role-tag watch" data-testid="nb-watch-badge">
              <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path
                  d="M1.6 8C3.2 5.1 5.4 3.8 8 3.8C10.6 3.8 12.8 5.1 14.4 8C12.8 10.9 10.6 12.2 8 12.2C5.4 12.2 3.2 10.9 1.6 8Z"
                  stroke="currentColor"
                  stroke-width="1.45"
                />
                <circle cx="8" cy="8" r="2" fill="currentColor" />
              </svg>
              观战同步
              <span class="nb-live-dot" aria-hidden="true" />
            </span>

            <strong class="nb-player-name">
              {{ session.is_my_turn ? currentDisplayName : `${currentDisplayName} 正在拆弹` }}
            </strong>
            <span v-if="session.current_player_offline" class="nb-offline-tag">已离线 · 即将代选</span>
          </div>
          <div class="nb-turn-sub">
            <template v-if="session.is_my_turn">
              {{ session.is_final_trap
                ? '仅剩最后一个数字，请点击下方按钮引爆结算'
                : '现在轮到你操作！请点击下方任意 1 个安全数字键（超时自动替选）' }}
            </template>
            <template v-else>
              当前为观战同步状态，等待 <strong>{{ currentDisplayName }}</strong> 做出选择
            </template>
          </div>
        </div>

        <div v-if="countdownSec !== null" class="nb-timer-readout">
          <span class="nb-timer-sec" data-testid="nb-turn-timer">{{ countdownSec }}s</span>
          <span class="nb-timer-label">{{ session.is_my_turn ? '请立即操作' : 'TA 剩余时间' }}</span>
        </div>
      </div>

      <!-- 区域 C：实体数字键帽托盘（实线操作盘 vs 虚线观战锁定盘） -->
      <div
        class="nb-keypad-tray"
        :class="{
          'is-mine': Boolean(session.is_my_turn),
          'is-watch': !session.is_my_turn,
          'is-trapped': Boolean(session.is_final_trap),
        }"
      >
        <div class="nb-keypad-head">
          <span v-if="session.is_my_turn && session.is_final_trap" class="nb-tray-cue trap">
            <span class="nb-tray-dot" />
            <span>终极绝杀 · 点击下方数字引爆</span>
          </span>
          <span v-else-if="session.is_my_turn" class="nb-tray-cue mine">
            <span class="nb-tray-dot" />
            <span>轮到你落子 · 请点击选择 1 个安全数字</span>
          </span>
          <span v-else class="nb-tray-cue watch">
            <svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <rect x="3.5" y="7.2" width="9" height="6.8" rx="1.8" stroke="currentColor" stroke-width="1.5" />
              <path d="M5.5 7.2V5.2A2.5 2.5 0 0 1 10.5 5.2V7.2" stroke="currentColor" stroke-width="1.5" />
            </svg>
            <span>观战锁定 · 「{{ currentDisplayName }}」的候选键（暂不可点）</span>
          </span>

          <span v-if="session.last_move" class="nb-last-inline" data-testid="nb-last-move">
            <svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path
                d="M8 1.6L13.4 3.8V7.8C13.4 11.1 11.1 13.6 8 14.6C4.9 13.6 2.6 11.1 2.6 7.8V3.8L8 1.6Z"
                stroke="currentColor"
                stroke-width="1.5"
                stroke-linejoin="round"
              />
              <path d="M5.6 8.1L7.3 9.8L10.6 6.3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <span>上步 {{ session.last_move.name }}</span>
            <span class="nb-last-num">{{ session.last_move.number }}</span>
            <span>{{ session.last_move.auto ? `(${autoReasonText(session.last_move.auto_reason)})` : '安全' }}</span>
          </span>
          <span v-else class="nb-last-inline">本轮首步</span>
        </div>

        <div class="nb-choices-grid" :class="choicesGridClass" data-testid="nb-choices-grid">
          <button
            v-for="num in choiceList"
            :key="`${session.turn_no}-${num}`"
            type="button"
            class="nb-keycap-btn"
            :class="{
              'is-clickable': Boolean(session.is_my_turn && !submitting),
              'is-watching': !session.is_my_turn,
              'is-trapped': Boolean(session.is_final_trap),
            }"
            :data-testid="`nb-choice-${num}`"
            :disabled="!session.is_my_turn || submitting || isEnded"
            @mouseenter="onChoiceEnter(num)"
            @mouseleave="onChoiceLeave(num)"
            @click="onPick(num)"
          >
            <span class="nb-keycap-val">{{ num }}</span>
            <span class="nb-keycap-hint">
              <template v-if="session.is_my_turn">
                <svg
                  v-if="session.is_final_trap"
                  width="11"
                  height="11"
                  viewBox="0 0 16 16"
                  fill="none"
                  aria-hidden="true"
                >
                  <circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.6" />
                  <circle cx="8" cy="8" r="2.2" fill="currentColor" />
                </svg>
                {{ session.is_final_trap ? '引爆' : '选择' }}
              </template>
              <template v-else>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <rect x="3.5" y="7.2" width="9" height="6.8" rx="1.8" stroke="currentColor" stroke-width="1.5" />
                  <path d="M5.5 7.2V5.2A2.5 2.5 0 0 1 10.5 5.2V7.2" stroke="currentColor" stroke-width="1.5" />
                </svg>
                观战
              </template>
            </span>
          </button>
        </div>
      </div>
    </template>

    <!-- 区域 D：底部极简历史轨迹带 -->
    <div v-if="recentMoves.length > 0" class="nb-history-rail" data-testid="nb-moves-strip">
      <span class="nb-history-label">轨迹</span>
      <div
        v-for="mv in recentMoves"
        :key="`mv-${mv.turn_no}`"
        class="nb-move-chip"
        :class="{ 'is-boom': mv.result === 'boom' }"
      >
        <span>#{{ mv.turn_no }} {{ mv.name }}</span>
        <b>{{ mv.number }}</b>
        <span v-if="mv.auto" class="nb-auto-mini">代选</span>
        <span v-if="mv.result === 'boom'" class="nb-mv-icon boom" aria-hidden="true">
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
            <path d="M8 1.2L9.7 5.2L14 4.4L11.2 7.8L14.4 11.1L10 10.8L8.2 14.8L6.3 10.8L2 11.4L4.8 8L1.8 4.6L6.2 5.2L8 1.2Z" fill="currentColor" />
          </svg>
        </span>
        <span v-else class="nb-mv-icon safe" aria-hidden="true">
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
            <path
              d="M8 1.6L13.4 3.8V7.8C13.4 11.1 11.1 13.6 8 14.6C4.9 13.6 2.6 11.1 2.6 7.8V3.8L8 1.6Z"
              stroke="currentColor"
              stroke-width="1.5"
              stroke-linejoin="round"
            />
            <path d="M5.6 8.1L7.3 9.8L10.6 6.3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </span>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { hostBridge } from '../bridge'
import { useStudentColorScheme } from '../theme'
import { playBombSound } from './bombAudio'
import type { InteractionSessionPayload } from './types'

const props = defineProps<{
  session: InteractionSessionPayload
  submitting?: boolean
}>()

const emit = defineEmits<{
  (e: 'pick', num: number, turnNo: number): void
}>()

const AVATAR_PALETTE = ['#0284c7', '#7c3aed', '#059669', '#d97706', '#e11d48', '#4f46e5']
const TIMER_CIRC = 2 * Math.PI * 21

const colorScheme = useStudentColorScheme()
const stageRef = ref<HTMLElement | null>(null)
const fxCanvasRef = ref<HTMLCanvasElement | null>(null)

const muted = ref(false)
const brokenAvatars = reactive(new Set<string>())
const localRemainingMs = ref<number | null>(null)
const hoveredChoice = ref<number | null>(null)
const shiftSide = ref<'low' | 'high' | null>(null)
const boomShaking = ref(false)
const mineSweepActive = ref(false)
const turnCueVisible = ref(false)
const turnCueTone = ref<'mine' | 'trap' | 'watch'>('mine')
const turnCueText = ref('')

let deadlinePerfMs: number | null = null
let timerId: number | null = null
let lastTickSec: number | null = null
let turnSoundTimer: number | null = null
let cueHideTimer: number | null = null
let shiftClearTimer: number | null = null
let shakeClearTimer: number | null = null
let sweepClearTimer: number | null = null

interface FxParticle {
  x: number
  y: number
  vx: number
  vy: number
  size: number
  color: string
  alpha: number
  decay: number
  gravity: number
  shape: 'diamond' | 'shard' | 'circle'
  rot: number
  vrot: number
}

interface FxRing {
  x: number
  y: number
  r: number
  maxR: number
  alpha: number
  color: string
  width: number
  dashed: boolean
}

let particles: FxParticle[] = []
let rings: FxRing[] = []
let fxRafId = 0

const isEnded = computed(() =>
  Boolean(props.session.ended || props.session.exploded || props.session.status === 'closed'),
)
const minVal = computed(() => Number(props.session.min_val ?? 1))
const maxVal = computed(() => Number(props.session.max_val ?? 100))
const lowVal = computed(() => Number(props.session.current_low ?? minVal.value))
const highVal = computed(() => Number(props.session.current_high ?? maxVal.value))
const spanVal = computed(() => Math.max(1, maxVal.value - minVal.value))
const totalCount = computed(() => Math.max(1, maxVal.value - minVal.value + 1))
const remainingCount = computed(() => Math.max(1, highVal.value - lowVal.value + 1))
const eliminatedCount = computed(() => Math.max(0, totalCount.value - remainingCount.value))
const eliminatedPct = computed(() => Math.round((eliminatedCount.value / totalCount.value) * 100))
const hitRateText = computed(() => {
  const rem = remainingCount.value
  return rem >= 20 ? `${((1 / rem) * 100).toFixed(1)}%` : `${Math.min(100, Math.round((1 / rem) * 100))}%`
})

const safeLeftPct = computed(() => {
  const raw = ((lowVal.value - minVal.value) / spanVal.value) * 100
  return Math.max(0, Math.min(96, raw))
})

const safeWidthPct = computed(() => {
  const raw = ((highVal.value - lowVal.value) / spanVal.value) * 100
  return Math.max(3.5, Math.min(100 - safeLeftPct.value, raw))
})

const dangerLevel = computed(() => props.session.danger_level || 'normal')

const dangerLabel = computed(() => {
  if (props.session.exploded) return '已引爆'
  if (dangerLevel.value === 'final') return '终极绝杀'
  if (dangerLevel.value === 'critical') return '高危临界'
  if (dangerLevel.value === 'warning') return '警戒收紧'
  return '安全探索'
})

const lowSubnote = computed(() => {
  if (props.session.is_final_trap) return '唯一锁定'
  return lowVal.value > minVal.value ? `已排除 ${minVal.value}~${lowVal.value - 1}` : '起点边界'
})

const highSubnote = computed(() => {
  if (props.session.is_final_trap) return '必爆数字'
  return highVal.value < maxVal.value ? `已排除 ${highVal.value + 1}~${maxVal.value}` : '终点边界'
})

const bombVisual = computed(() => {
  const isDark = colorScheme.value === 'dark'
  const body = isDark ? '#1f2937' : '#1e293b'
  const rim = isDark ? '#475569' : '#334155'
  if (dangerLevel.value === 'warning') {
    return { body, rim, core: '#f59e0b', spark: '#f59e0b', sparkInner: '#fef3c7' }
  }
  if (dangerLevel.value === 'critical' || dangerLevel.value === 'final') {
    return { body, rim, core: '#ef4444', spark: '#f97316', sparkInner: '#fef08a' }
  }
  return { body, rim, core: '#0ea5e9', spark: '#38bdf8', sparkInner: '#e0f2fe' }
})

const choiceList = computed(() => props.session.current_choices ?? [])

const choicesGridClass = computed(() => {
  const len = choiceList.value.length
  if (len <= 1) return 'cols-1'
  if (len > 6) return 'cols-4'
  return ''
})

const currentDisplayName = computed(() => props.session.current_name || props.session.current_device_id || '同学')

const iExploded = computed(() =>
  Boolean(
    props.session.exploded &&
      props.session.my_device_id &&
      props.session.exploded_device_id === props.session.my_device_id,
  ),
)

const currentAvatarUrl = computed(() => {
  const rid = props.session.current_avatar_resource_id || ''
  return rid ? hostBridge.resourceUrl(rid) : ''
})

const turnTimeoutMs = computed(() => Math.max(1000, Number(props.session.turn_timeout_sec ?? 12) * 1000))
const countdownSec = computed<number | null>(() => {
  if (localRemainingMs.value === null) return null
  return Math.max(0, Math.ceil(localRemainingMs.value / 1000))
})
const isUrgent = computed(() => countdownSec.value !== null && countdownSec.value <= 3)

const timerDashOffset = computed(() => {
  if (localRemainingMs.value === null) return 0
  const pct = Math.max(0, Math.min(1, localRemainingMs.value / turnTimeoutMs.value))
  return TIMER_CIRC * (1 - pct)
})

const recentMoves = computed(() => [...(props.session.moves ?? [])].slice(-5).reverse())

const priorSafeMoves = computed(() => {
  const lastTurn = props.session.last_move?.turn_no
  return (props.session.moves ?? []).filter(
    (m) => m.result === 'safe' && (lastTurn === undefined || m.turn_no !== lastTurn),
  )
})

const lastPinPct = computed<number | null>(() => {
  if (!props.session.last_move) return null
  return Math.max(2, Math.min(98, pctOf(props.session.last_move.number)))
})

const hoveredPct = computed(() => (hoveredChoice.value === null ? 50 : pctOf(hoveredChoice.value)))

const rulerTicks = computed(() => {
  const list: Array<{ idx: number; xPct: number; h: number; inActive: boolean; opacity: number; width: number }> = []
  const count = 20
  for (let i = 0; i <= count; i += 1) {
    const xPct = (i / count) * 100
    const valAtTick = minVal.value + (spanVal.value * i) / count
    const isMajor = i % 5 === 0
    const inActive = valAtTick >= lowVal.value - 0.5 && valAtTick <= highVal.value + 0.5
    list.push({
      idx: i,
      xPct,
      h: isMajor ? 10 : i % 2 === 0 ? 6 : 4,
      inActive,
      opacity: inActive ? (isMajor ? 0.95 : 0.65) : isMajor ? 0.65 : 0.38,
      width: isMajor ? 1.5 : 1,
    })
  }
  return list
})

const scaleAnchors = computed(() =>
  [0, 0.25, 0.5, 0.75, 1].map((ratio, idx) => {
    const val = Math.round(minVal.value + spanVal.value * ratio)
    const inActive = val >= lowVal.value && val <= highVal.value
    const cls = idx === 0 ? 'is-first' : idx === 4 ? 'is-last' : ''
    const style = idx === 0 || idx === 4 ? undefined : { left: `${ratio * 100}%` }
    return { idx, val, inActive, cls, style }
  }),
)

function pctOf(val: number): number {
  return Math.max(0, Math.min(100, ((val - minVal.value) / spanVal.value) * 100))
}

function clampPinPct(pct: number): number {
  return Math.max(9, Math.min(91, pct))
}

function visualEffectsAllowed(): boolean {
  return props.session.enable_effects !== false
}

function soundEffectsAllowed(): boolean {
  return !muted.value && props.session.enable_effects !== false
}

function markBroken(url: string) {
  if (url) brokenAvatars.add(url)
}

function initialChar(name: string): string {
  const s = (name || '').trim()
  return s ? s.slice(0, 1).toUpperCase() : '?'
}

function fallbackColor(name: string): string {
  let h = 0
  for (let i = 0; i < name.length; i += 1) {
    h = (h * 31 + name.charCodeAt(i)) | 0
  }
  return AVATAR_PALETTE[Math.abs(h) % AVATAR_PALETTE.length]
}

function autoReasonText(reason?: string): string {
  if (reason === 'offline') return '离线替选'
  if (reason === 'teacher') return '老师替选'
  return '超时替选'
}

/* =========================================================================
   Canvas 2D 物理粒子与冲击波特效（安全降级，jsdom 下零报错）
   ========================================================================= */
function getFxContext(): { ctx: CanvasRenderingContext2D; width: number; height: number } | null {
  const canvas = fxCanvasRef.value
  const host = stageRef.value
  if (!canvas || !host || typeof window === 'undefined') return null
  if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent || '')) return null
  try {
    const ctx = canvas.getContext('2d')
    if (!ctx) return null
    const rect = host.getBoundingClientRect()
    const width = Math.max(1, Math.round(rect.width || host.clientWidth || 580))
    const height = Math.max(1, Math.round(rect.height || host.clientHeight || 460))
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    const targetW = Math.round(width * dpr)
    const targetH = Math.round(height * dpr)
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW
      canvas.height = targetH
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    return { ctx, width, height }
  } catch {
    return null
  }
}

function startFxLoop() {
  if (fxRafId || typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') return
  const step = () => {
    const env = getFxContext()
    if (!env) {
      particles = []
      rings = []
      fxRafId = 0
      return
    }
    const { ctx, width, height } = env
    ctx.clearRect(0, 0, width, height)

    for (let i = rings.length - 1; i >= 0; i -= 1) {
      const rg = rings[i]
      rg.r += (rg.maxR - rg.r) * 0.12 + 2.4
      rg.alpha *= 0.91
      if (rg.alpha <= 0.02 || rg.r >= rg.maxR) {
        rings.splice(i, 1)
        continue
      }
      ctx.save()
      ctx.globalAlpha = rg.alpha
      ctx.strokeStyle = rg.color
      ctx.lineWidth = rg.width
      if (rg.dashed && typeof ctx.setLineDash === 'function') ctx.setLineDash([7, 6])
      ctx.beginPath()
      ctx.arc(rg.x, rg.y, rg.r, 0, Math.PI * 2)
      ctx.stroke()
      ctx.restore()
    }

    for (let i = particles.length - 1; i >= 0; i -= 1) {
      const p = particles[i]
      p.x += p.vx
      p.y += p.vy
      p.vx *= 0.965
      p.vy = p.vy * 0.965 + p.gravity
      p.alpha -= p.decay
      if (p.vrot) p.rot += p.vrot
      if (p.alpha <= 0.02) {
        particles.splice(i, 1)
        continue
      }
      ctx.save()
      ctx.globalAlpha = Math.max(0, p.alpha)
      ctx.translate(p.x, p.y)
      ctx.rotate(p.rot)
      ctx.fillStyle = p.color
      if (p.shape === 'diamond') {
        ctx.beginPath()
        ctx.moveTo(0, -p.size)
        ctx.lineTo(p.size * 0.72, 0)
        ctx.lineTo(0, p.size)
        ctx.lineTo(-p.size * 0.72, 0)
        ctx.closePath()
        ctx.fill()
      } else if (p.shape === 'shard') {
        ctx.beginPath()
        ctx.moveTo(-p.size, -p.size * 0.35)
        ctx.lineTo(p.size * 1.2, 0)
        ctx.lineTo(-p.size * 0.5, p.size * 0.45)
        ctx.closePath()
        ctx.fill()
      } else {
        ctx.beginPath()
        ctx.arc(0, 0, p.size * 0.55, 0, Math.PI * 2)
        ctx.fill()
      }
      ctx.restore()
    }

    if (rings.length > 0 || particles.length > 0) {
      fxRafId = window.requestAnimationFrame(step)
    } else {
      ctx.clearRect(0, 0, width, height)
      fxRafId = 0
    }
  }
  fxRafId = window.requestAnimationFrame(step)
}

function spawnSafePulse() {
  if (!visualEffectsAllowed()) return
  const env = getFxContext()
  if (!env) return
  const cx = env.width / 2
  const cy = 96
  const isDark = colorScheme.value === 'dark'
  const col = isDark ? '#34d399' : '#059669'
  rings.push({ x: cx, y: cy, r: 16, maxR: 130, alpha: 0.7, color: col, width: 2.4, dashed: false })
  for (let i = 0; i < 14; i += 1) {
    const ang = (Math.PI * 2 * i) / 14 + (Math.random() - 0.5) * 0.2
    const spd = 2.0 + Math.random() * 2.4
    particles.push({
      x: cx,
      y: cy,
      vx: Math.cos(ang) * spd,
      vy: Math.sin(ang) * spd * 0.7,
      size: 2.5 + Math.random() * 2.2,
      color: i % 2 === 0 ? col : isDark ? '#38bdf8' : '#0284c7',
      alpha: 1,
      decay: 0.032 + Math.random() * 0.014,
      gravity: 0.04,
      shape: 'diamond',
      rot: ang,
      vrot: 0,
    })
  }
  startFxLoop()
}

function spawnTurnPulse(isTrap: boolean) {
  if (!visualEffectsAllowed()) return
  const env = getFxContext()
  if (!env) return
  const cx = env.width / 2
  const cy = Math.min(env.height * 0.54, 268)
  const col = isTrap ? '#ef4444' : '#10b981'
  rings.push({ x: cx, y: cy, r: 20, maxR: 160, alpha: 0.65, color: col, width: 2.5, dashed: false })
  for (let i = 0; i < 12; i += 1) {
    const ang = (Math.PI * 2 * i) / 12
    const spd = 2.0 + Math.random() * 2.0
    particles.push({
      x: cx,
      y: cy,
      vx: Math.cos(ang) * spd * 1.35,
      vy: Math.sin(ang) * spd * 0.55,
      size: 2.3 + Math.random() * 1.7,
      color: col,
      alpha: 0.9,
      decay: 0.036,
      gravity: 0.02,
      shape: 'diamond',
      rot: ang,
      vrot: 0,
    })
  }
  startFxLoop()
}

function spawnExplosionFx() {
  if (!visualEffectsAllowed()) return
  const env = getFxContext()
  if (!env) return
  const cx = env.width / 2
  const cy = env.height * 0.44
  const palette = ['#ef4444', '#f97316', '#f59e0b', '#fbbf24', '#dc2626', '#ffffff']
  rings.push({ x: cx, y: cy, r: 18, maxR: 250, alpha: 0.92, color: '#ef4444', width: 4, dashed: false })
  rings.push({ x: cx, y: cy, r: 10, maxR: 195, alpha: 0.75, color: '#f59e0b', width: 2.2, dashed: true })
  rings.push({ x: cx, y: cy, r: 24, maxR: 310, alpha: 0.5, color: '#f97316', width: 1.5, dashed: false })
  for (let i = 0; i < 46; i += 1) {
    const ang = Math.random() * Math.PI * 2
    const spd = 2.8 + Math.random() * 7.6
    particles.push({
      x: cx,
      y: cy,
      vx: Math.cos(ang) * spd,
      vy: Math.sin(ang) * spd - 1.2,
      size: 3 + Math.random() * 5.2,
      color: palette[i % palette.length],
      alpha: 1,
      decay: 0.016 + Math.random() * 0.018,
      gravity: 0.14,
      shape: i % 3 === 0 ? 'shard' : i % 3 === 1 ? 'diamond' : 'circle',
      rot: Math.random() * Math.PI * 2,
      vrot: (Math.random() - 0.5) * 0.28,
    })
  }
  startFxLoop()
}

function triggerTurnCue() {
  if (cueHideTimer !== null) {
    window.clearTimeout(cueHideTimer)
    cueHideTimer = null
  }
  if (isEnded.value) {
    turnCueVisible.value = false
    return
  }
  if (props.session.is_my_turn) {
    if (props.session.is_final_trap) {
      turnCueTone.value = 'trap'
      turnCueText.value = '终极绝杀 · 轮到你触发最后 1 个数字'
    } else {
      turnCueTone.value = 'mine'
      turnCueText.value = '轮到你拆弹 · 请立即选择安全数字'
    }
    if (visualEffectsAllowed()) {
      mineSweepActive.value = false
      void nextTick(() => {
        mineSweepActive.value = true
        if (sweepClearTimer !== null) window.clearTimeout(sweepClearTimer)
        sweepClearTimer = window.setTimeout(() => {
          mineSweepActive.value = false
          sweepClearTimer = null
        }, 900)
      })
      spawnTurnPulse(Boolean(props.session.is_final_trap))
    }
  } else {
    turnCueTone.value = 'watch'
    turnCueText.value = `观战同步 · 当前由「${currentDisplayName.value}」拆弹`
  }

  turnCueVisible.value = true
  cueHideTimer = window.setTimeout(() => {
    turnCueVisible.value = false
    cueHideTimer = null
  }, props.session.is_my_turn ? 1650 : 1300)
}

function clearTimer() {
  if (timerId !== null) {
    window.clearInterval(timerId)
    timerId = null
  }
}

function syncTurnTimer() {
  clearTimer()
  lastTickSec = null
  if (isEnded.value) {
    localRemainingMs.value = 0
    deadlinePerfMs = null
    return
  }
  let ms: number | null = null
  if (typeof props.session.turn_remaining_ms === 'number' && Number.isFinite(props.session.turn_remaining_ms)) {
    ms = Math.max(0, props.session.turn_remaining_ms)
  } else if (props.session.turn_expires_at) {
    const parsed = Date.parse(props.session.turn_expires_at)
    if (Number.isFinite(parsed)) ms = Math.max(0, parsed - Date.now())
  }
  if (ms === null) {
    localRemainingMs.value = null
    deadlinePerfMs = null
    return
  }
  deadlinePerfMs = performance.now() + ms
  localRemainingMs.value = ms

  const tick = () => {
    if (deadlinePerfMs === null || isEnded.value) {
      clearTimer()
      return
    }
    const left = Math.max(0, deadlinePerfMs - performance.now())
    localRemainingMs.value = left
    const sec = Math.ceil(left / 1000)
    if (sec >= 1 && sec <= 3 && sec !== lastTickSec) {
      lastTickSec = sec
      if (soundEffectsAllowed() && props.session.is_my_turn) {
        playBombSound('tick')
      }
    }
    if (left <= 0) {
      clearTimer()
    }
  }
  timerId = window.setInterval(tick, 120)
}

function onChoiceEnter(num: number) {
  hoveredChoice.value = num
}

function onChoiceLeave(num: number) {
  if (hoveredChoice.value === num) {
    hoveredChoice.value = null
  }
}

function onPick(num: number) {
  if (!props.session.is_my_turn || props.submitting || isEnded.value) return
  emit('pick', num, Number(props.session.turn_no ?? 1))
}

watch(
  () => [props.session.session_id, props.session.turn_no, props.session.turn_expires_at, props.session.turn_remaining_ms, isEnded.value],
  () => {
    hoveredChoice.value = null
    syncTurnTimer()
  },
  { immediate: true },
)

watch(
  () => [lowVal.value, highVal.value] as const,
  ([newLo, newHi], oldVal) => {
    if (!oldVal) return
    const [oldLo, oldHi] = oldVal
    if (newLo > oldLo) {
      shiftSide.value = 'low'
    } else if (newHi < oldHi) {
      shiftSide.value = 'high'
    } else {
      return
    }
    if (shiftClearTimer !== null) window.clearTimeout(shiftClearTimer)
    shiftClearTimer = window.setTimeout(() => {
      shiftSide.value = null
      shiftClearTimer = null
    }, 480)
  },
)

watch(
  () => [props.session.session_id, props.session.turn_no, props.session.exploded, isEnded.value] as const,
  ([newSid, newTurn, newExp, newEnded], oldVal) => {
    const prevSid = oldVal?.[0]
    const prevTurn = oldVal?.[1]
    const prevExp = oldVal?.[2]

    if (newExp && !prevExp) {
      turnCueVisible.value = false
      if (soundEffectsAllowed()) playBombSound('boom')
      if (visualEffectsAllowed()) {
        boomShaking.value = true
        if (shakeClearTimer !== null) window.clearTimeout(shakeClearTimer)
        shakeClearTimer = window.setTimeout(() => {
          boomShaking.value = false
          shakeClearTimer = null
        }, 620)
        void nextTick(() => spawnExplosionFx())
      }
      return
    }

    if (newEnded) {
      turnCueVisible.value = false
      return
    }

    const isNewTurn = prevTurn !== undefined && (newTurn !== prevTurn || newSid !== prevSid)
    if (isNewTurn) {
      if (props.session.last_move?.result === 'safe') {
        if (soundEffectsAllowed()) {
          playBombSound(dangerLevel.value === 'critical' || dangerLevel.value === 'final' ? 'danger' : 'safe')
        }
        void nextTick(() => spawnSafePulse())
      }
      void nextTick(() => triggerTurnCue())
      if (props.session.is_my_turn && soundEffectsAllowed()) {
        if (turnSoundTimer !== null) window.clearTimeout(turnSoundTimer)
        turnSoundTimer = window.setTimeout(() => {
          if (soundEffectsAllowed() && props.session.is_my_turn && !isEnded.value) {
            playBombSound('turn')
          }
        }, 160)
      }
    } else if (prevTurn === undefined) {
      void nextTick(() => triggerTurnCue())
      if (props.session.is_my_turn && soundEffectsAllowed()) {
        playBombSound('turn')
      }
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  clearTimer()
  if (turnSoundTimer !== null) window.clearTimeout(turnSoundTimer)
  if (cueHideTimer !== null) window.clearTimeout(cueHideTimer)
  if (shiftClearTimer !== null) window.clearTimeout(shiftClearTimer)
  if (shakeClearTimer !== null) window.clearTimeout(shakeClearTimer)
  if (sweepClearTimer !== null) window.clearTimeout(sweepClearTimer)
  if (fxRafId && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
    window.cancelAnimationFrame(fxRafId)
    fxRafId = 0
  }
  particles = []
  rings = []
})
</script>

<style scoped>
/* =========================================================================
   双主题高对比语义令牌（彻底杜绝浅色模式白底浅白字）
   ========================================================================= */
.nb-stage {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 11px;
  min-height: 100%;

  /* Dark 默认令牌 */
  --nb-surface: #171d27;
  --nb-surface-alt: #1c2431;
  --nb-well: #0c1017;
  --nb-well-hatch: rgba(148, 163, 184, 0.14);
  --nb-line: #283244;
  --nb-line-strong: #3d4b63;

  --nb-ink: #f1f5f9;
  --nb-ink-2: #cbd5e1;
  --nb-ink-muted: #8b9bb4;

  --nb-safe: #38bdf8;
  --nb-safe-strong: #0ea5e9;
  --nb-safe-bg: rgba(14, 165, 233, 0.14);
  --nb-safe-border: rgba(56, 189, 248, 0.44);

  --nb-warn: #fbbf24;
  --nb-warn-strong: #f59e0b;
  --nb-warn-bg: rgba(245, 158, 11, 0.15);
  --nb-warn-border: rgba(251, 191, 36, 0.48);

  --nb-danger: #f87171;
  --nb-danger-strong: #ef4444;
  --nb-danger-bg: rgba(239, 68, 68, 0.17);
  --nb-danger-border: rgba(248, 113, 113, 0.54);

  --nb-turn: #34d399;
  --nb-turn-strong: #10b981;
  --nb-turn-bg: rgba(16, 185, 129, 0.15);
  --nb-turn-border: rgba(52, 211, 153, 0.5);
  --nb-turn-bar-mine-bg: rgba(16, 185, 129, 0.13);
  --nb-turn-bar-watch-bg: #131923;
  --nb-watch-badge-bg: #334155;
  --nb-watch-badge-ink: #f1f5f9;
  --nb-tray-mine-bg: rgba(16, 185, 129, 0.075);
  --nb-tray-mine-border: rgba(52, 211, 153, 0.6);
  --nb-tray-watch-bg: rgba(15, 20, 29, 0.65);
  --nb-tray-watch-border: #334155;
  --nb-tray-trap-bg: rgba(239, 68, 68, 0.1);
  --nb-tray-trap-border: rgba(248, 113, 113, 0.72);

  --nb-key-bg: #1e2736;
  --nb-key-bg-hover: #253348;
  --nb-key-border: #36455d;
  --nb-key-border-hover: #38bdf8;
  --nb-key-ledge: #0b0f16;
  --nb-key-ledge-hover: #0369a1;
  --nb-key-ink: #f8fafc;
  --nb-key-sub: #7dd3fc;

  --nb-key-watch-bg: #131923;
  --nb-key-watch-border: #283244;
  --nb-key-watch-ink: #cbd5e1;

  --nb-key-trap-bg: #2f1419;
  --nb-key-trap-bg-hover: #3f181f;
  --nb-key-trap-border: #f87171;
  --nb-key-trap-ledge: #7f1d1d;
  --nb-key-trap-ink: #fecdd3;

  --nb-boom-panel-bg: linear-gradient(180deg, rgba(127, 29, 29, 0.34) 0%, #171d27 62%, rgba(153, 27, 27, 0.22) 100%);
  --nb-boom-panel-border: rgba(248, 113, 113, 0.65);
  --nb-boom-task-bg: rgba(245, 158, 11, 0.12);
  --nb-boom-task-border: rgba(251, 191, 36, 0.42);
  --nb-boom-task-ink: #fde68a;

  --nb-active: var(--nb-safe);
  --nb-active-strong: var(--nb-safe-strong);
  --nb-active-bg: var(--nb-safe-bg);
  --nb-active-border: var(--nb-safe-border);
}

/* Light 浅色模式高对比覆写（响应 theme.ts） */
.nb-stage.scheme-light {
  --nb-surface: #ffffff;
  --nb-surface-alt: #f7f9fc;
  --nb-well: #e8edf5;
  --nb-well-hatch: rgba(71, 85, 105, 0.13);
  --nb-line: #d4dce8;
  --nb-line-strong: #b4c2d6;

  --nb-ink: #0f172a;
  --nb-ink-2: #334155;
  --nb-ink-muted: #526176;

  --nb-safe: #0369a1;
  --nb-safe-strong: #0284c7;
  --nb-safe-bg: #e0f2fe;
  --nb-safe-border: #7dd3fc;

  --nb-warn: #b45309;
  --nb-warn-strong: #d97706;
  --nb-warn-bg: #fef3c7;
  --nb-warn-border: #f59e0b;

  --nb-danger: #b91c1c;
  --nb-danger-strong: #dc2626;
  --nb-danger-bg: #fee2e2;
  --nb-danger-border: #f87171;

  --nb-turn: #047857;
  --nb-turn-strong: #059669;
  --nb-turn-bg: #d1fae5;
  --nb-turn-border: #34d399;
  --nb-turn-bar-mine-bg: #ecfdf5;
  --nb-turn-bar-watch-bg: #f1f5f9;
  --nb-watch-badge-bg: #334155;
  --nb-watch-badge-ink: #ffffff;
  --nb-tray-mine-bg: rgba(16, 185, 129, 0.055);
  --nb-tray-mine-border: #10b981;
  --nb-tray-watch-bg: #f6f8fb;
  --nb-tray-watch-border: #b8c4d4;
  --nb-tray-trap-bg: rgba(225, 29, 72, 0.06);
  --nb-tray-trap-border: #e11d48;

  --nb-key-bg: #ffffff;
  --nb-key-bg-hover: #f0f7ff;
  --nb-key-border: #bcc9dc;
  --nb-key-border-hover: #0284c7;
  --nb-key-ledge: #cbd5e1;
  --nb-key-ledge-hover: #7dd3fc;
  --nb-key-ink: #0f172a;
  --nb-key-sub: #0369a1;

  --nb-key-watch-bg: #edf1f7;
  --nb-key-watch-border: #cbd5e1;
  --nb-key-watch-ink: #334155;

  --nb-key-trap-bg: #fff1f2;
  --nb-key-trap-bg-hover: #ffe4e6;
  --nb-key-trap-border: #e11d48;
  --nb-key-trap-ledge: #fda4af;
  --nb-key-trap-ink: #9f1239;

  --nb-boom-panel-bg: linear-gradient(180deg, #fff5f5 0%, #ffffff 62%, #fef2f2 100%);
  --nb-boom-panel-border: #ef4444;
  --nb-boom-task-bg: #fffbeb;
  --nb-boom-task-border: #f59e0b;
  --nb-boom-task-ink: #78350f;
}

.nb-stage.danger-warning {
  --nb-active: var(--nb-warn);
  --nb-active-strong: var(--nb-warn-strong);
  --nb-active-bg: var(--nb-warn-bg);
  --nb-active-border: var(--nb-warn-border);
}

.nb-stage.danger-critical,
.nb-stage.danger-final,
.nb-stage.is-exploded {
  --nb-active: var(--nb-danger);
  --nb-active-strong: var(--nb-danger-strong);
  --nb-active-bg: var(--nb-danger-bg);
  --nb-active-border: var(--nb-danger-border);
}

.nb-stage.shake-boom {
  animation: stage-boom-shake 0.56s cubic-bezier(0.36, 0.07, 0.19, 0.97) both;
}

@keyframes stage-boom-shake {
  0%, 100% { transform: translate(0, 0); }
  12% { transform: translate(-7px, -4px) rotate(-0.6deg); }
  24% { transform: translate(7px, 3px) rotate(0.6deg); }
  38% { transform: translate(-5px, 2px) rotate(-0.4deg); }
  52% { transform: translate(5px, -2px) rotate(0.4deg); }
  68% { transform: translate(-2px, 1px); }
  84% { transform: translate(2px, -1px); }
}

.nb-fx-canvas {
  position: absolute;
  inset: -14px -18px;
  width: calc(100% + 36px);
  height: calc(100% + 28px);
  pointer-events: none;
  z-index: 20;
}

/* 回合交接瞬时无遮挡浮章 */
.nb-turn-cue {
  position: absolute;
  top: 2px;
  left: 50%;
  transform: translate(-50%, -14px) scale(0.95);
  z-index: 30;
  pointer-events: none;
  opacity: 0;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 15px;
  border-radius: 999px;
  font-size: 12.5px;
  font-weight: 800;
  letter-spacing: 0.02em;
  white-space: nowrap;
  box-shadow: 0 10px 26px rgba(15, 23, 42, 0.24);
  transition: transform 0.26s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s ease;
}

.nb-turn-cue.is-visible {
  opacity: 1;
  transform: translate(-50%, 0) scale(1);
}

.nb-turn-cue.tone-mine {
  background: #059669;
  color: #ffffff;
  border: 1px solid #34d399;
}

.nb-turn-cue.tone-trap {
  background: #dc2626;
  color: #ffffff;
  border: 1px solid #fca5a5;
}

.nb-turn-cue.tone-watch {
  background: #1e293b;
  color: #f8fafc;
  border: 1px solid #64748b;
}

/* 顶部极简指挥条 */
.nb-topbar {
  position: relative;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.nb-round-chips {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.nb-round-mono {
  font-family: ui-monospace, 'Cascadia Code', Consolas, monospace;
  font-size: 11px;
  font-weight: 700;
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--nb-well);
  color: var(--nb-ink-2);
  border: 1px solid var(--nb-line);
  letter-spacing: 0.03em;
  flex-shrink: 0;
}

.nb-mission {
  font-size: 13px;
  font-weight: 600;
  color: var(--nb-ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nb-sound-btn {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 8px;
  border: 1px solid var(--nb-line);
  background: var(--nb-surface);
  color: var(--nb-ink-2);
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
  transition: border-color 0.14s ease, color 0.14s ease;
}

.nb-sound-btn:hover {
  border-color: var(--nb-line-strong);
  color: var(--nb-ink);
}

.nb-sound-btn.is-muted {
  color: var(--nb-ink-muted);
}

/* =========================================================================
   区域 A：精密游标区间仪（无顶部彩条）
   ========================================================================= */
.nb-caliper-panel {
  position: relative;
  z-index: 2;
  background: var(--nb-surface);
  border: 1px solid var(--nb-line);
  border-radius: 14px;
  padding: 11px 15px 11px;
  transition: border-color 0.25s ease;
}

.nb-stage.danger-warning .nb-caliper-panel {
  border-color: var(--nb-warn-border);
}

.nb-stage.danger-critical .nb-caliper-panel,
.nb-stage.danger-final .nb-caliper-panel {
  border-color: var(--nb-danger-border);
}

.nb-caliper-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.nb-caliper-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--nb-ink-muted);
}

.nb-danger-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  background: var(--nb-active-bg);
  color: var(--nb-active);
  border: 1px solid var(--nb-active-border);
}

.nb-danger-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--nb-active-strong);
}

.nb-stage.danger-critical .nb-danger-dot,
.nb-stage.danger-final .nb-danger-dot {
  animation: dot-blink 0.65s ease-in-out infinite;
}

@keyframes dot-blink {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.35; transform: scale(0.75); }
}

.nb-caliper-hero {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: 12px;
  padding: 2px 0 8px;
}

.nb-bound-col {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.nb-bound-col.is-low {
  align-items: flex-end;
  text-align: right;
}

.nb-bound-col.is-high {
  align-items: flex-start;
  text-align: left;
}

.nb-bound-cap {
  font-size: 11px;
  font-weight: 600;
  color: var(--nb-ink-muted);
  letter-spacing: 0.03em;
}

.nb-bound-num {
  font-size: 38px;
  line-height: 1.04;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  color: var(--nb-ink);
  transition: color 0.2s ease, transform 0.2s ease;
}

.nb-bound-num.flash-shift {
  animation: num-bump 0.42s cubic-bezier(0.22, 1, 0.36, 1);
  color: var(--nb-active);
}

@keyframes num-bump {
  0% { transform: scale(1.22); }
  60% { transform: scale(0.96); }
  100% { transform: scale(1); }
}

.nb-bound-sub {
  font-size: 11px;
  font-weight: 600;
  color: var(--nb-ink-muted);
  font-variant-numeric: tabular-nums;
}

.nb-bound-sub.is-trimmed {
  color: var(--nb-ink-2);
}

.nb-bomb-core-slot {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 78px;
}

.nb-bomb-svg {
  width: 64px;
  height: 64px;
  display: block;
  overflow: visible;
}

.nb-stage.danger-normal .nb-bomb-core-pulse {
  animation: core-pulse 2.2s ease-in-out infinite;
  transform-origin: 34px 40px;
}

.nb-stage.danger-warning .nb-bomb-core-pulse {
  animation: core-pulse 1.15s ease-in-out infinite;
  transform-origin: 34px 40px;
}

.nb-stage.danger-critical .nb-bomb-core-pulse,
.nb-stage.danger-final .nb-bomb-core-pulse {
  animation: core-pulse-fast 0.48s ease-in-out infinite;
  transform-origin: 34px 40px;
}

.nb-stage.danger-critical .nb-bomb-body,
.nb-stage.danger-final .nb-bomb-body {
  animation: bomb-tremble 0.22s linear infinite;
  transform-origin: 34px 40px;
}

.nb-bomb-spark {
  animation: spark-flicker 0.34s ease-in-out infinite alternate;
  transform-origin: 50px 14px;
}

.nb-stage.danger-critical .nb-bomb-spark,
.nb-stage.danger-final .nb-bomb-spark {
  animation: spark-flicker 0.14s ease-in-out infinite alternate;
}

.nb-trap-reticle {
  animation: reticle-spin 7s linear infinite;
  transform-origin: 34px 40px;
}

@keyframes core-pulse {
  0%, 100% { opacity: 0.92; transform: scale(1); }
  50% { opacity: 0.52; transform: scale(0.88); }
}

@keyframes core-pulse-fast {
  0%, 100% { opacity: 1; transform: scale(1.08); }
  50% { opacity: 0.4; transform: scale(0.82); }
}

@keyframes bomb-tremble {
  0%, 100% { transform: translate(0, 0); }
  25% { transform: translate(-0.8px, 0.5px); }
  50% { transform: translate(0.8px, -0.5px); }
  75% { transform: translate(-0.5px, -0.5px); }
}

@keyframes spark-flicker {
  0% { transform: scale(0.82) rotate(-8deg); opacity: 0.78; }
  100% { transform: scale(1.18) rotate(10deg); opacity: 1; }
}

@keyframes reticle-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

/* 三层精密标尺 */
.nb-ruler-wrap {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.nb-ruler-pin-lane {
  position: relative;
  height: 19px;
  width: 100%;
}

.nb-ruler-pin-idle {
  position: absolute;
  left: 50%;
  bottom: 2px;
  transform: translateX(-50%);
  font-size: 10px;
  font-weight: 600;
  color: var(--nb-ink-muted);
  white-space: nowrap;
  pointer-events: none;
  transition: opacity 0.14s ease;
}

.nb-ruler-pin-lane.is-aiming .nb-ruler-pin-tag.is-last,
.nb-ruler-pin-lane.is-aiming .nb-ruler-pin-idle {
  opacity: 0.15;
}

.nb-ruler-pin-tag {
  position: absolute;
  bottom: 2px;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  pointer-events: none;
  transition: left 0.24s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.14s ease;
}

.nb-ruler-pin-tag.is-last {
  background: var(--nb-well);
  color: var(--nb-ink-2);
  border: 1px solid var(--nb-line-strong);
  z-index: 2;
}

.nb-ruler-pin-tag.is-last::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 100%;
  width: 1.5px;
  height: 5px;
  background: var(--nb-line-strong);
  transform: translateX(-50%);
}

.nb-ruler-pin-tag.is-hover {
  background: var(--nb-active-strong);
  color: #ffffff;
  border: 1px solid var(--nb-active-strong);
  z-index: 5;
  opacity: 0;
  box-shadow: 0 2px 6px rgba(15, 23, 42, 0.18);
}

.nb-ruler-pin-tag.is-hover.visible {
  opacity: 1;
}

.nb-ruler-pin-tag.is-hover::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 100%;
  width: 0;
  height: 0;
  border-left: 4px solid transparent;
  border-right: 4px solid transparent;
  border-top: 4px solid var(--nb-active-strong);
  transform: translateX(-50%);
}

.nb-ruler-track {
  position: relative;
  height: 20px;
  border-radius: 6px;
  background: repeating-linear-gradient(
    -45deg,
    var(--nb-well),
    var(--nb-well) 4px,
    var(--nb-well-hatch) 4px,
    var(--nb-well-hatch) 8px
  );
  border: 1px solid var(--nb-line);
  overflow: visible;
}

.nb-ruler-active {
  position: absolute;
  top: -1px;
  bottom: -1px;
  border-radius: 5px;
  background: var(--nb-active-bg);
  border: 2px solid var(--nb-active-strong);
  transition: left 0.36s cubic-bezier(0.22, 1, 0.36, 1), width 0.36s cubic-bezier(0.22, 1, 0.36, 1), border-color 0.25s ease;
}

.nb-ruler-jaw {
  position: absolute;
  width: 8px;
  height: 6px;
  color: var(--nb-active-strong);
  pointer-events: none;
  display: flex;
  align-items: center;
  justify-content: center;
}

.nb-ruler-jaw.top-left { top: -6px; left: -4px; }
.nb-ruler-jaw.top-right { top: -6px; right: -4px; }
.nb-ruler-jaw.bot-left { bottom: -6px; left: -4px; transform: rotate(180deg); }
.nb-ruler-jaw.bot-right { bottom: -6px; right: -4px; transform: rotate(180deg); }

.nb-ruler-hist-dot {
  position: absolute;
  top: 50%;
  width: 4px;
  height: 10px;
  border-radius: 2px;
  background: var(--nb-ink-muted);
  opacity: 0.52;
  transform: translate(-50%, -50%);
  z-index: 2;
  pointer-events: none;
}

.nb-ruler-choice-tick {
  position: absolute;
  top: 50%;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--nb-active);
  opacity: 0.55;
  transform: translate(-50%, -50%);
  z-index: 3;
  pointer-events: none;
  transition: transform 0.14s ease, opacity 0.14s ease;
}

.nb-ruler-choice-tick.is-aimed {
  opacity: 1;
  width: 8px;
  height: 8px;
  background: var(--nb-surface);
  border: 2.2px solid var(--nb-active-strong);
  transform: translate(-50%, -50%) scale(1.25);
  z-index: 6;
}

.nb-ruler-last-pin {
  position: absolute;
  top: 50%;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--nb-surface);
  border: 2px solid var(--nb-ink-2);
  transform: translate(-50%, -50%);
  transition: left 0.32s ease;
  z-index: 4;
}

.nb-ruler-aim-line {
  position: absolute;
  top: -3px;
  bottom: -5px;
  width: 2px;
  background: var(--nb-active-strong);
  transform: translateX(-50%);
  opacity: 0;
  pointer-events: none;
  z-index: 5;
  transition: left 0.12s ease, opacity 0.14s ease;
}

.nb-ruler-aim-line.visible {
  opacity: 0.92;
}

.nb-ruler-ticks-svg {
  display: block;
  width: 100%;
  height: 11px;
  overflow: visible;
}

.nb-ruler-scale-nums {
  position: relative;
  height: 14px;
  font-size: 10px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--nb-ink-muted);
}

.nb-ruler-scale-num {
  position: absolute;
  top: 0;
  transform: translateX(-50%);
  line-height: 1.2;
}

.nb-ruler-scale-num.is-first { left: 0; transform: translateX(0); }
.nb-ruler-scale-num.is-last { left: 100%; transform: translateX(-100%); }
.nb-ruler-scale-num.in-range { color: var(--nb-ink-2); font-weight: 700; }

.nb-ruler-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 3px;
  padding-top: 6px;
  border-top: 1px solid var(--nb-line);
  font-size: 11px;
  color: var(--nb-ink-muted);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.nb-ruler-stat {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--nb-ink-2);
}

.nb-ruler-stat b {
  color: var(--nb-ink);
  font-weight: 800;
}

.nb-ruler-stat b.accent {
  color: var(--nb-active);
}

.nb-final-trap {
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--nb-danger-bg);
  border: 1px solid var(--nb-danger-border);
  color: var(--nb-danger);
  font-size: 12px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
}

/* =========================================================================
   区域 B：拆弹人状态与环形秒表条（轮到我 vs 观战中强反差）
   ========================================================================= */
.nb-turn-bar {
  position: relative;
  z-index: 2;
  overflow: hidden;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 9px 14px;
  border-radius: 12px;
  background: var(--nb-surface);
  border: 1.5px solid var(--nb-line);
  transition: border-color 0.2s ease, background-color 0.2s ease, box-shadow 0.2s ease;
}

.nb-turn-bar.is-mine {
  border-color: var(--nb-turn-strong);
  background: var(--nb-turn-bar-mine-bg);
  box-shadow: 0 4px 14px rgba(16, 185, 129, 0.12);
}

.nb-turn-bar.is-mine::after {
  content: '';
  position: absolute;
  inset: 0;
  background: linear-gradient(105deg, transparent 25%, rgba(16, 185, 129, 0.16) 50%, transparent 75%);
  transform: translateX(-110%);
  pointer-events: none;
}

.nb-turn-bar.is-mine.flash-turn::after {
  animation: mine-sweep 0.85s cubic-bezier(0.22, 1, 0.36, 1) forwards;
}

@keyframes mine-sweep {
  from { transform: translateX(-110%); }
  to { transform: translateX(120%); }
}

.nb-turn-bar.is-watch {
  border-color: var(--nb-line-strong);
  background: var(--nb-turn-bar-watch-bg);
}

.nb-turn-bar.is-urgent {
  border-color: var(--nb-danger-strong);
  box-shadow: 0 4px 14px rgba(220, 38, 38, 0.16);
}

.nb-avatar-ring-wrap {
  position: relative;
  width: 48px;
  height: 48px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
}

.nb-avatar-beacon {
  position: absolute;
  inset: -3px;
  border-radius: 50%;
  border: 2px solid var(--nb-turn-strong);
  opacity: 0;
  pointer-events: none;
  animation: beacon-ring 1.6s ease-out infinite;
}

.nb-turn-bar.is-urgent .nb-avatar-beacon {
  border-color: var(--nb-danger-strong);
  animation-duration: 0.9s;
}

@keyframes beacon-ring {
  0% { transform: scale(0.92); opacity: 0.72; }
  100% { transform: scale(1.24); opacity: 0; }
}

.nb-avatar-timer-svg {
  position: absolute;
  inset: 0;
  width: 48px;
  height: 48px;
  transform: rotate(-90deg);
}

.nb-avatar-timer-track {
  fill: none;
  stroke: var(--nb-well);
  stroke-width: 3.5;
}

.nb-avatar-timer-fill {
  fill: none;
  stroke: var(--nb-ink-muted);
  stroke-width: 3.5;
  stroke-linecap: round;
  transition: stroke-dashoffset 0.14s linear, stroke 0.2s ease;
}

.nb-turn-bar.is-mine .nb-avatar-timer-fill {
  stroke: var(--nb-turn-strong);
}

.nb-turn-bar.is-urgent .nb-avatar-timer-fill {
  stroke: var(--nb-danger-strong);
}

.nb-avatar-disc {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
  font-weight: 800;
  color: #ffffff;
  object-fit: cover;
}

.nb-turn-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.nb-turn-headline {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
}

.nb-role-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px 3px 7px;
  border-radius: 6px;
  font-size: 11.5px;
  font-weight: 800;
  line-height: 1.2;
  letter-spacing: 0.02em;
}

.nb-role-tag svg {
  flex-shrink: 0;
  display: block;
}

.nb-role-tag.mine {
  background: var(--nb-turn-strong);
  color: #ffffff;
}

.nb-role-tag.watch {
  background: var(--nb-watch-badge-bg);
  color: var(--nb-watch-badge-ink);
}

.nb-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  animation: live-blink 1.4s ease-in-out infinite;
}

@keyframes live-blink {
  0%, 100% { opacity: 0.95; transform: scale(1); }
  50% { opacity: 0.3; transform: scale(0.75); }
}

.nb-player-name {
  font-size: 14px;
  font-weight: 800;
  color: var(--nb-ink);
}

.nb-offline-tag {
  font-size: 11px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--nb-warn-bg);
  color: var(--nb-warn);
  border: 1px solid var(--nb-warn-border);
}

.nb-turn-sub {
  font-size: 12px;
  color: var(--nb-ink-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.nb-turn-bar.is-mine .nb-turn-sub {
  color: var(--nb-turn);
  font-weight: 600;
}

.nb-turn-sub strong {
  color: var(--nb-ink);
  font-weight: 800;
}

.nb-timer-readout {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  min-width: 56px;
}

.nb-timer-sec {
  font-size: 22px;
  line-height: 1;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
  color: var(--nb-ink);
}

.nb-turn-bar.is-mine .nb-timer-sec {
  color: var(--nb-turn);
}

.nb-turn-bar.is-urgent .nb-timer-sec {
  color: var(--nb-danger);
  animation: urgent-tick 0.6s ease-in-out infinite;
}

@keyframes urgent-tick {
  0%, 100% { transform: scale(1); }
  50% { transform: scale(1.1); }
}

.nb-timer-label {
  margin-top: 3px;
  font-size: 10px;
  font-weight: 700;
  color: var(--nb-ink-muted);
}

/* =========================================================================
   区域 C：实体数字键托盘（实线操作盘 vs 虚线观战锁定盘）
   ========================================================================= */
.nb-keypad-tray {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 10px 12px 12px;
  border-radius: 13px;
  border: 1.5px solid var(--nb-line);
  background: var(--nb-surface);
  transition: border-color 0.2s ease, background-color 0.2s ease;
}

.nb-keypad-tray.is-mine {
  border-style: solid;
  border-color: var(--nb-tray-mine-border);
  background: var(--nb-tray-mine-bg);
}

.nb-keypad-tray.is-mine.is-trapped {
  border-color: var(--nb-tray-trap-border);
  background: var(--nb-tray-trap-bg);
}

.nb-keypad-tray.is-watch {
  border-style: dashed;
  border-color: var(--nb-tray-watch-border);
  background: var(--nb-tray-watch-bg);
}

.nb-keypad-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  font-weight: 700;
}

.nb-tray-cue {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nb-tray-cue.mine { color: var(--nb-turn); }
.nb-tray-cue.trap { color: var(--nb-danger); }
.nb-tray-cue.watch { color: var(--nb-ink-2); }

.nb-tray-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
  flex-shrink: 0;
  animation: dot-blink 1.1s ease-in-out infinite;
}

.nb-last-inline {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--nb-ink-muted);
  font-size: 11.5px;
  font-weight: 600;
  flex-shrink: 0;
}

.nb-last-inline svg {
  color: var(--nb-turn);
  flex-shrink: 0;
}

.nb-last-num {
  font-family: ui-monospace, 'Cascadia Code', Consolas, monospace;
  font-weight: 800;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--nb-surface);
  color: var(--nb-ink);
  border: 1px solid var(--nb-line);
}

.nb-choices-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.nb-choices-grid.cols-4 {
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.nb-choices-grid.cols-1 {
  grid-template-columns: 1fr;
}

.nb-keycap-btn {
  position: relative;
  appearance: none;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 64px;
  padding: 8px 6px;
  border-radius: 12px;
  border: 1.5px solid var(--nb-key-border);
  background: var(--nb-key-bg);
  color: var(--nb-key-ink);
  box-shadow: 0 3px 0 var(--nb-key-ledge);
  cursor: pointer;
  transition:
    transform 0.12s cubic-bezier(0.22, 1, 0.36, 1),
    box-shadow 0.12s ease,
    border-color 0.14s ease,
    background-color 0.14s ease;
}

.nb-choices-grid.cols-4 .nb-keycap-btn {
  min-height: 52px;
  padding: 6px;
}

.nb-keycap-btn::before,
.nb-keycap-btn::after {
  content: '';
  position: absolute;
  width: 7px;
  height: 7px;
  opacity: 0;
  transition: opacity 0.14s ease, transform 0.14s ease;
  pointer-events: none;
}

.nb-keycap-btn::before {
  top: 6px;
  left: 6px;
  border-top: 2px solid var(--nb-key-border-hover);
  border-left: 2px solid var(--nb-key-border-hover);
  border-top-left-radius: 2px;
  transform: translate(2px, 2px);
}

.nb-keycap-btn::after {
  bottom: 6px;
  right: 6px;
  border-bottom: 2px solid var(--nb-key-border-hover);
  border-right: 2px solid var(--nb-key-border-hover);
  border-bottom-right-radius: 2px;
  transform: translate(-2px, -2px);
}

.nb-keycap-btn.is-clickable:hover:not(:disabled) {
  transform: translateY(-2px);
  background: var(--nb-key-bg-hover);
  border-color: var(--nb-key-border-hover);
  box-shadow: 0 5px 0 var(--nb-key-ledge-hover);
}

.nb-keycap-btn.is-clickable:hover:not(:disabled)::before,
.nb-keycap-btn.is-clickable:hover:not(:disabled)::after {
  opacity: 1;
  transform: translate(0, 0);
}

.nb-keycap-btn.is-clickable:active:not(:disabled) {
  transform: translateY(2px);
  box-shadow: 0 1px 0 var(--nb-key-ledge-hover);
}

.nb-stage.danger-warning .nb-keycap-btn.is-clickable:hover:not(:disabled),
.nb-stage.danger-critical .nb-keycap-btn.is-clickable:hover:not(:disabled) {
  border-color: var(--nb-active-strong);
  box-shadow: 0 5px 0 var(--nb-active-border);
}

.nb-stage.danger-warning .nb-keycap-btn::before,
.nb-stage.danger-warning .nb-keycap-btn::after,
.nb-stage.danger-critical .nb-keycap-btn::before,
.nb-stage.danger-critical .nb-keycap-btn::after {
  border-color: var(--nb-active-strong);
}

.nb-keycap-btn.is-watching {
  background: var(--nb-key-watch-bg);
  border: 1.5px dashed var(--nb-key-watch-border);
  color: var(--nb-key-watch-ink);
  box-shadow: none;
  cursor: default;
}

.nb-keycap-btn.is-trapped {
  min-height: 78px;
  background: var(--nb-key-trap-bg);
  border: 2px solid var(--nb-key-trap-border);
  color: var(--nb-key-trap-ink);
  box-shadow: 0 4px 0 var(--nb-key-trap-ledge);
}

.nb-keycap-btn.is-trapped::before,
.nb-keycap-btn.is-trapped::after {
  border-color: var(--nb-danger-strong);
  opacity: 0.7;
  transform: none;
}

.nb-keycap-btn.is-trapped.is-clickable:hover:not(:disabled) {
  background: var(--nb-key-trap-bg-hover);
  border-color: var(--nb-danger-strong);
  box-shadow: 0 6px 0 var(--nb-key-trap-ledge);
}

.nb-keycap-val {
  font-size: 25px;
  font-weight: 800;
  line-height: 1.05;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
}

.nb-choices-grid.cols-4 .nb-keycap-val {
  font-size: 20px;
}

.nb-keycap-btn.is-trapped .nb-keycap-val {
  font-size: 32px;
}

.nb-keycap-hint {
  margin-top: 3px;
  font-size: 11px;
  font-weight: 700;
  color: var(--nb-key-sub);
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.nb-stage.danger-warning .nb-keycap-btn.is-clickable .nb-keycap-hint,
.nb-stage.danger-critical .nb-keycap-btn.is-clickable .nb-keycap-hint {
  color: var(--nb-active);
}

.nb-keycap-btn.is-watching .nb-keycap-hint {
  color: var(--nb-ink-muted);
  font-weight: 600;
}

.nb-keycap-btn.is-trapped .nb-keycap-hint {
  color: var(--nb-danger);
}

/* =========================================================================
   区域 D：历史轨迹带
   ========================================================================= */
.nb-history-rail {
  position: relative;
  z-index: 2;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
}

.nb-history-rail::-webkit-scrollbar {
  display: none;
}

.nb-history-label {
  font-size: 11px;
  font-weight: 700;
  color: var(--nb-ink-muted);
  flex-shrink: 0;
  margin-right: 2px;
}

.nb-move-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border-radius: 7px;
  background: var(--nb-surface);
  border: 1px solid var(--nb-line);
  font-size: 11px;
  font-weight: 600;
  color: var(--nb-ink-2);
  white-space: nowrap;
  flex-shrink: 0;
}

.nb-move-chip b {
  color: var(--nb-ink);
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}

.nb-move-chip.is-boom {
  background: var(--nb-danger-bg);
  border-color: var(--nb-danger-border);
  color: var(--nb-danger);
}

.nb-move-chip.is-boom b {
  color: var(--nb-danger);
}

.nb-auto-mini {
  padding: 0 4px;
  border-radius: 4px;
  background: var(--nb-warn-bg);
  color: var(--nb-warn);
  font-size: 10px;
  font-weight: 700;
}

.nb-mv-icon {
  display: inline-flex;
  align-items: center;
}

.nb-mv-icon.safe { color: var(--nb-turn); }
.nb-mv-icon.boom { color: var(--nb-danger); }

/* =========================================================================
   引爆结算卡 & 老师提前结束卡
   ========================================================================= */
.nb-boom-panel {
  position: relative;
  z-index: 2;
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 20px;
  border-radius: 14px;
  background: var(--nb-boom-panel-bg);
  border: 1.5px solid var(--nb-boom-panel-border);
  text-align: center;
  overflow: hidden;
}

.nb-boom-emblem {
  position: relative;
  width: 104px;
  height: 104px;
  display: flex;
  align-items: center;
  justify-content: center;
  animation: boom-pop 0.45s cubic-bezier(0.22, 1, 0.36, 1) both;
}

@keyframes boom-pop {
  0% { transform: scale(0.45); opacity: 0; }
  65% { transform: scale(1.08); opacity: 1; }
  100% { transform: scale(1); opacity: 1; }
}

.nb-boom-outer-ring {
  animation: boom-ring-breathe 2.6s ease-in-out infinite;
  transform-origin: 52px 52px;
}

@keyframes boom-ring-breathe {
  0%, 100% { transform: scale(1) rotate(0deg); opacity: 0.55; }
  50% { transform: scale(1.04) rotate(8deg); opacity: 0.85; }
}

.nb-boom-num-overlay {
  position: absolute;
  font-size: 32px;
  font-weight: 900;
  font-variant-numeric: tabular-nums;
  color: #ffffff;
  text-shadow: 0 2px 6px rgba(127, 29, 29, 0.6);
  letter-spacing: -0.02em;
}

.nb-boom-title {
  margin: 0;
  font-size: 20px;
  font-weight: 800;
  color: var(--nb-danger);
}

.nb-boom-desc {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--nb-ink-2);
}

.nb-boom-desc strong {
  color: var(--nb-ink);
  font-weight: 800;
}

.nb-boom-task-card {
  margin-top: 4px;
  width: 100%;
  max-width: 440px;
  padding: 9px 14px;
  border-radius: 10px;
  background: var(--nb-boom-task-bg);
  border: 1px solid var(--nb-boom-task-border);
  color: var(--nb-boom-task-ink);
  font-size: 13px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}

.nb-closed-panel {
  position: relative;
  z-index: 2;
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 24px 20px;
  border-radius: 14px;
  background: var(--nb-surface);
  border: 1px solid var(--nb-line);
  text-align: center;
}

.nb-closed-title {
  margin: 0;
  font-size: 18px;
  font-weight: 800;
  color: var(--nb-ink);
}

.nb-closed-sub {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--nb-ink-2);
}

.nb-closed-reveal {
  display: inline-flex;
  align-items: center;
  padding: 4px 12px;
  border-radius: 8px;
  background: var(--nb-safe-bg);
  border: 1px solid var(--nb-safe-border);
  color: var(--nb-safe);
  font-size: 15px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}
</style>
