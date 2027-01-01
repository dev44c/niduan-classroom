<template>
  <el-dropdown
    class="seat-cell" trigger="click" placement="bottom-start"
    @command="(cmd: string) => emit('command', cmd)"
  >
    <div
      class="desk" :class="[seat.statusKey, { dim, hit, selected }]"
      :data-seat-key="seat.key"
      @contextmenu.prevent.stop="emit('seat-contextmenu', $event)"
    >
      <span class="sdot" :style="{ background: DOT[seat.statusKey] || 'var(--text-muted)' }"></span>
      <div class="no">{{ seat.no }}号</div>
      <div class="nm" :title="`${seat.name} · ${seat.sub}`">
        {{ seat.name }}<span v-if="seat.mode === 'extra'" class="extra-badge">临时</span>
        <span v-if="seat.checkedOutAt" class="co-badge" :title="`签退时间 ${seat.checkedOutAt}`">已退</span>
      </div>
      <div class="sub">
        <template v-if="seat.device && (seat.statusKey === 'present' || seat.statusKey === 'late')">
          <el-icon class="dev-ico"><Monitor /></el-icon>
          <span class="dev">{{ seat.device }}</span>
          <span class="time" v-if="seat.time">{{ seat.time }}</span>
        </template>
        <span v-else class="mini-tag" :class="seat.statusKey">{{ seat.mode === 'device-unbound' ? '空位·未签到' : (LABEL[seat.statusKey] || seat.statusKey) }}</span>
      </div>
    </div>

    <template #dropdown>
      <el-dropdown-menu>
        <template v-if="seat.mode === 'roster'">
          <el-dropdown-item command="present">补签（计出勤）</el-dropdown-item>
          <el-dropdown-item command="late">标记迟到</el-dropdown-item>
          <el-dropdown-item command="early_leave">标记早退</el-dropdown-item>
          <el-dropdown-item command="leave">标记请假</el-dropdown-item>
          <el-dropdown-item command="absent">标记缺勤</el-dropdown-item>
          <el-dropdown-item command="auto" divided>清除标记</el-dropdown-item>
          <el-dropdown-item command="note" divided>写备注</el-dropdown-item>
          <el-dropdown-item v-if="seat.statusKey === 'makeup'" command="unmakeup" divided>取消补课</el-dropdown-item>
          <el-dropdown-item v-else command="makeup" divided>标记补课</el-dropdown-item>
          <el-dropdown-item v-if="seat.hasBinding && seat.checkoutOpen && !seat.checkedOutAt" command="proxy-checkout" divided>代签退</el-dropdown-item>
          <el-dropdown-item v-if="seat.hasBinding && seat.checkoutOpen && !seat.checkedOutAt && seat.deviceId" command="resend-checkout">重发签退弹窗</el-dropdown-item>
          <el-dropdown-item v-if="seat.hasBinding" command="unbind" divided>解绑</el-dropdown-item>
        </template>
        <template v-else-if="seat.mode === 'extra'">
          <el-dropdown-item command="add-roster">加入名册</el-dropdown-item>
          <el-dropdown-item v-if="seat.checkoutOpen && !seat.checkedOutAt" command="proxy-checkout">代签退</el-dropdown-item>
          <el-dropdown-item command="unbind" divided>解绑</el-dropdown-item>
        </template>
        <template v-else-if="seat.mode === 'device-bound'">
          <el-dropdown-item v-if="seat.checkoutOpen && !seat.checkedOutAt" command="proxy-checkout">代签退</el-dropdown-item>
          <el-dropdown-item v-if="seat.checkoutOpen && !seat.checkedOutAt && seat.deviceId" command="resend-checkout">重发签退弹窗</el-dropdown-item>
          <el-dropdown-item command="unbind">解绑</el-dropdown-item>
        </template>
        <template v-else>
          <el-dropdown-item command="assign">指定签到</el-dropdown-item>
          <el-dropdown-item command="resend">重发签到</el-dropdown-item>
          <el-dropdown-item v-if="seat.forceActive" command="cancel-force" divided>取消该机强制签到</el-dropdown-item>
        </template>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<script lang="ts">
export interface BoardSeat {
  key: string
  no: number
  name: string
  sub: string
  statusKey: 'present' | 'pending' | 'absent' | 'leave' | 'late' | 'early_leave' | 'makeup'
  device: string
  time: string
  mode: 'roster' | 'device-bound' | 'device-unbound' | 'extra'
  studentId: string
  deviceId: string
  hasBinding: boolean
  checkedOutAt?: string
  checkoutOpen?: boolean
  forceActive?: boolean
  raw: any
}
</script>

<script setup lang="ts">
import { Monitor } from '@element-plus/icons-vue'

defineProps<{ seat: BoardSeat; dim?: boolean; hit?: boolean; selected?: boolean }>()
const emit = defineEmits<{ command: [cmd: string]; 'seat-contextmenu': [e: MouseEvent] }>()

const DOT: Record<string, string> = {
  present: 'var(--success)', late: 'var(--warning)', early_leave: 'var(--warning)',
  leave: 'var(--warning)', absent: 'var(--danger)', makeup: 'var(--accent)', pending: 'var(--text-muted)',
}
const LABEL: Record<string, string> = {
  present: '已签到', pending: '等待签到', absent: '缺勤', leave: '请假',
  late: '迟到', early_leave: '早退', makeup: '补课',
}
</script>

<style scoped>
.seat-cell { display: block; width: 100%; cursor: pointer; }
.desk {
  position: relative; background: color-mix(in oklch, var(--bg-hover), transparent 45%);
  border: 1px solid var(--border-color); border-radius: var(--radius-md);
  padding: 9px 11px 10px; min-height: 68px;
  transition: transform .14s, box-shadow .14s, border-color .14s, opacity .14s, background .14s;
}
.desk:hover { transform: translateY(-2px); box-shadow: var(--shadow-hover); background: var(--bg-hover); }
.no { font-size: 10px; color: var(--text-muted); opacity: .7; font-variant-numeric: tabular-nums; }
.nm { font-size: 13.5px; font-weight: 600; margin-top: 1px; line-height: 1.15; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sub { margin-top: 7px; font-size: 10.5px; color: var(--text-muted); display: flex; align-items: center; gap: 5px; min-height: 16px; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; }
.dev-ico { font-size: 12px; flex: none; }
.dev { overflow: hidden; text-overflow: ellipsis; }
.time { margin-left: auto; opacity: .8; flex: none; }
.sdot { position: absolute; top: 9px; right: 9px; width: 8px; height: 8px; border-radius: 50%; }

.desk.present { background: color-mix(in oklch, var(--success), transparent 88%); border-color: color-mix(in oklch, var(--success), transparent 66%); }
.desk.present .sdot { box-shadow: 0 0 0 3px color-mix(in oklch, var(--success), transparent 82%); }
.desk.late { background: color-mix(in oklch, var(--warning), transparent 90%); border-color: color-mix(in oklch, var(--warning), transparent 70%); }
.desk.leave, .desk.early_leave { border-style: dashed; }
.desk.absent { border-color: color-mix(in oklch, var(--danger), transparent 70%); }
.desk.makeup { border-color: color-mix(in oklch, var(--accent), transparent 60%); }
.desk.pending { opacity: .58; border-style: dashed; }
.desk.pending .nm, .desk.leave .nm, .desk.absent .nm { color: var(--text-muted); }
.desk.dim { opacity: .2; filter: saturate(.3); }
.desk.hit { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.desk.selected { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent); }
.desk.selected::after { content: ""; position: absolute; inset: 0; border-radius: inherit; background: var(--accent-soft); opacity: .35; pointer-events: none; }

.mini-tag { font-size: 10px; padding: 0 7px; border-radius: 5px; font-weight: 600; line-height: 16px; }
.mini-tag.pending { background: var(--bg-hover); color: var(--text-muted); }
.mini-tag.leave, .mini-tag.early_leave, .mini-tag.late { background: color-mix(in oklch, var(--warning), transparent 82%); color: var(--warning); }
.mini-tag.absent { background: color-mix(in oklch, var(--danger), transparent 84%); color: var(--danger); }
.mini-tag.makeup { background: var(--accent-soft); color: var(--accent); }

.extra-badge {
  display: inline-block; margin-left: 5px; padding: 0 5px;
  font-size: 10px; font-weight: 600; line-height: 15px; border-radius: 4px;
  background: color-mix(in oklch, var(--warning), transparent 82%); color: var(--warning);
  vertical-align: 1px;
}

.co-badge {
  display: inline-block; margin-left: 5px; padding: 0 5px;
  font-size: 10px; font-weight: 600; line-height: 15px; border-radius: 4px;
  background: color-mix(in oklch, var(--success), transparent 82%); color: var(--success);
  vertical-align: 1px;
}
</style>
