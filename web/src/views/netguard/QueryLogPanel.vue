<template>
  <div class="ng-querylog">
    <UiToolbar class="ql-toolbar">
      <template #filters>
        <el-select
          v-model="logDeviceId"
          placeholder="全部设备"
          filterable
          clearable
          style="width: 200px"
          @change="reloadLog"
        >
          <DeviceOptions :devices="devices.devices">
            <template #default="{ device }">
              <el-option :value="device.id" :label="deviceDisplayName(device)" />
            </template>
          </DeviceOptions>
        </el-select>

        <el-input
          v-model="logDomain"
          placeholder="按域名搜索"
          clearable
          :disabled="logRealtime"
          style="width: 180px"
          @keyup.enter="reloadLog"
          @clear="reloadLog"
        />

        <el-select v-model="logKind" clearable placeholder="全部类型" style="width: 112px" @change="reloadLog">
          <el-option label="DNS" value="dns" />
          <el-option label="HTTP" value="http" />
        </el-select>

        <el-select v-model="logSince" :disabled="logRealtime" style="width: 132px" @change="reloadLog">
          <el-option label="最近 24 小时" :value="24" />
          <el-option label="最近 7 天" :value="168" />
          <el-option label="不限时间" :value="0" />
        </el-select>

        <el-switch v-model="logBlockedOnly" active-text="仅看拦截" @change="reloadLog" />
        <el-switch
          v-model="logRealtime"
          active-text="实时拉取"
          :disabled="!logDeviceId"
          title="从选中的在线设备实时拉取本地日志（需设备在线）"
          @change="reloadLog"
        />
      </template>
      <template #right>
        <UiButton size="sm" :loading="logLoading" @click="reloadLog">
          <template #icon><el-icon><Refresh /></el-icon></template>
          刷新
        </UiButton>
      </template>
    </UiToolbar>

    <div class="log-hint">
      {{
        logRealtime
          ? '实时模式：直接向选中的在线设备拉取本地审计日志（设备离线时会返回失败）。'
          : '缓存模式：读取客户端自动上报至服务端的审计日志，设备离线亦可查询；支持快捷加入规则库。'
      }}
    </div>

    <!-- 移动端：卡片列表 -->
    <div v-if="isMobile" v-loading="logLoading" class="card-list">
      <MobileListCard v-for="(row, i) in logRows" :key="row.id ?? i">
        <template #title><code class="domain-code">{{ row.domain || row.url || '—' }}</code></template>
        <template #status>
          <UiBadge :tone="row.blocked ? 'bad' : 'ok'">{{ row.blocked ? '已拦截' : '放行' }}</UiBadge>
        </template>
        <template #meta>
          <span>{{ (row.kind || '').toUpperCase() }}</span>
          <span>{{ row.ts }}</span>
          <span v-if="row.device_id">{{ devName(row.device_id) }}</span>
          <span v-if="row.matched_rule || row.matched_keyword">
            命中：{{ row.matched_rule || row.matched_keyword }}
          </span>
          <span v-if="row.title" class="ellipsis">{{ row.title }}</span>
        </template>
        <template #actions>
          <el-dropdown @command="(cmd: string) => onLogAction(cmd, row)">
            <UiButton variant="text" size="sm">
              快捷加规则 <el-icon class="el-icon--right"><ArrowDown /></el-icon>
            </UiButton>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="block_domain" :disabled="!row.domain">加入拦截域名</el-dropdown-item>
                <el-dropdown-item command="allow_domain" :disabled="!row.domain">加入放行白名单</el-dropdown-item>
                <el-dropdown-item command="scan_domain" :disabled="!row.domain">加入深度扫描</el-dropdown-item>
                <el-dropdown-item command="keyword_title" :disabled="!row.title">从标题提取关键词</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </MobileListCard>
      <UiEmpty v-if="!logRows.length && !logLoading" description="暂无符合条件的查询日志" />
    </div>

    <!-- 桌面端：表格 -->
    <el-table v-else :data="logRows" stripe size="small" v-loading="logLoading" class="ql-table">
      <el-table-column prop="ts" label="时间" width="172" />
      <el-table-column v-if="!logDeviceId" label="设备" width="140" show-overflow-tooltip>
        <template #default="{ row }">{{ row.device_id ? devName(row.device_id) : '—' }}</template>
      </el-table-column>
      <el-table-column label="类型" width="70">
        <template #default="{ row }">
          <UiBadge tone="muted">{{ (row.kind || '').toUpperCase() }}</UiBadge>
        </template>
      </el-table-column>
      <el-table-column prop="domain" label="域名" min-width="170" show-overflow-tooltip>
        <template #default="{ row }"><code class="domain-code">{{ row.domain || '—' }}</code></template>
      </el-table-column>
      <el-table-column prop="url" label="网址" min-width="200" show-overflow-tooltip />
      <el-table-column prop="title" label="网页标题" min-width="160" show-overflow-tooltip />
      <el-table-column label="命中规则" width="180" show-overflow-tooltip>
        <template #default="{ row }">
          <el-tooltip
            v-if="row.extras && (row.extras.hit_scope || row.extras.score || row.extras.snippet)"
            :content="`位置: ${row.extras.hit_scope || '-'} | 分数: ${row.extras.score ?? '-'} | 片段: ${row.extras.snippet || '-'}`"
            placement="top"
          >
            <span>{{ row.matched_rule || row.matched_keyword || '—' }}</span>
          </el-tooltip>
          <span v-else>{{ row.matched_rule || row.matched_keyword || '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="结果" width="94">
        <template #default="{ row }">
          <UiBadge :tone="row.blocked ? 'bad' : (row.category === 'keyword_audit' ? 'warn' : 'ok')">
            {{ row.blocked ? '已拦截' : (row.category === 'keyword_audit' ? '仅审计' : '放行') }}
          </UiBadge>
        </template>
      </el-table-column>
      <el-table-column label="快捷操作" width="124" fixed="right" align="right">
        <template #default="{ row }">
          <el-dropdown @command="(cmd: string) => onLogAction(cmd, row)">
            <UiButton variant="text" size="sm">
              加规则 <el-icon class="el-icon--right"><ArrowDown /></el-icon>
            </UiButton>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="block_domain" :disabled="!row.domain">加入拦截域名</el-dropdown-item>
                <el-dropdown-item command="allow_domain" :disabled="!row.domain">加入放行白名单</el-dropdown-item>
                <el-dropdown-item command="scan_domain" :disabled="!row.domain">加入深度扫描</el-dropdown-item>
                <el-dropdown-item command="keyword_title" :disabled="!row.title">从标题提取关键词</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </el-table-column>
      <template #empty>
        <UiEmpty description="暂无符合条件的查询日志" />
      </template>
    </el-table>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'NgQueryLogPanel' })
import { ref, onMounted, onActivated } from 'vue'
import { Refresh, ArrowDown } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useIsMobile } from '@/utils/responsive'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import { UiToolbar, UiButton, UiBadge, UiEmpty } from '@/components/ui'
import { useAuthStore } from '@/stores/auth'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import {
  getDeviceAuditLog, getCachedAuditLogs,
  addBlockRule, addAllowRule, addScanRule, addKeyword,
  type Layer,
} from '@/api/netguard'
import { createLatestRequest } from '@/utils/latestRequest'

const isMobile = useIsMobile(900)
const auth = useAuthStore()
const devices = useDevicesStore()

const logDeviceId = ref('')
const logDomain = ref('')
const logKind = ref('')
const logSince = ref(24)
const logBlockedOnly = ref(false)
const logRealtime = ref(false)
const logRows = ref<any[]>([])
const logLoading = ref(false)

const logGuard = createLatestRequest()
const initGuard = createLatestRequest()
let hasMounted = false

function devName(id: string): string {
  const dev = devices.devices.find((d) => d.id === id)
  return dev ? deviceDisplayName(dev) : id
}

function resolveQuickAddScope(row: any): { layer: Layer; target_id: string; scopeText: string } {
  if (auth.isAdmin) {
    return { layer: 'global', target_id: '', scopeText: '全部设备默认' }
  }
  const did = String(row?.device_id || logDeviceId.value || '').trim()
  if (did) {
    return { layer: 'device', target_id: did, scopeText: `设备 ${devName(did)}` }
  }
  return { layer: 'global', target_id: '', scopeText: '全部设备默认' }
}

async function reloadLog() {
  const token = logGuard.next()
  const realtime = logRealtime.value
  const deviceId = logDeviceId.value
  const kind = logKind.value
  const blockedOnly = logBlockedOnly.value
  const since = logSince.value
  const domain = logDomain.value.trim()
  logLoading.value = true
  try {
    if (realtime && deviceId) {
      const res: any = await getDeviceAuditLog(deviceId, {
        limit: 500,
        kind: kind || undefined,
        blocked_only: blockedOnly,
      })
      if (!logGuard.isCurrent(token)) return
      logRows.value = (res?.result?.logs || []).map((r: any) => ({ ...r, device_id: r.device_id || deviceId }))
    } else {
      const lt = kind === 'http' ? 'proxy' : (kind === 'dns' ? 'dns' : '')
      const res: any = await getCachedAuditLogs({
        device_id: deviceId || undefined,
        log_type: lt || undefined,
        blocked_only: blockedOnly,
        domain: domain || undefined,
        since_hours: since || undefined,
        limit: 500,
      })
      if (!logGuard.isCurrent(token)) return
      logRows.value = (res?.logs || []).map((r: any) => ({
        ...r,
        kind: r.log_type === 'dns' ? 'dns' : 'http',
      }))
    }
  } catch (e: any) {
    if (!logGuard.isCurrent(token)) return
    ElMessage.error('查询日志失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    if (logGuard.isCurrent(token)) logLoading.value = false
  }
}

async function onLogAction(cmd: string, row: any) {
  const target = resolveQuickAddScope(row)
  try {
    if (cmd === 'block_domain') {
      await addBlockRule({
        pattern: row.domain,
        layer: target.layer,
        target_id: target.target_id,
        note: '来自查询日志',
      })
      ElMessage.success(`已将 ${row.domain} 加入${target.scopeText}拦截域名，正在通知在线设备同步`)
    } else if (cmd === 'allow_domain') {
      await addAllowRule({
        pattern: row.domain,
        layer: target.layer,
        target_id: target.target_id,
        note: '来自查询日志',
      })
      ElMessage.success(`已将 ${row.domain} 加入${target.scopeText}放行白名单，正在通知在线设备同步`)
    } else if (cmd === 'scan_domain') {
      await addScanRule({
        pattern: row.domain,
        layer: target.layer,
        target_id: target.target_id,
        note: '来自查询日志',
      })
      ElMessage.success(`已将 ${row.domain} 加入${target.scopeText}深度扫描域名，正在通知在线设备同步`)
    } else if (cmd === 'keyword_title') {
      let kw = ''
      try {
        const r = await ElMessageBox.prompt('确认要添加的网页关键词（将匹配网址与网页标题）', '提取关键词', {
          inputValue: row.title,
          confirmButtonText: '添加',
          cancelButtonText: '取消',
        })
        kw = (r.value || '').trim()
      } catch {
        return
      }
      if (kw) {
        await addKeyword({
          keyword: kw,
          match_type: 'any',
          layer: target.layer,
          target_id: target.target_id,
          note: '来自查询日志',
        })
        ElMessage.success(`已将关键词加入${target.scopeText}，正在通知在线设备同步`)
      }
    }
  } catch (e: any) {
    const status = e?.response?.status
    if (status === 409) {
      ElMessage.warning('该规则已存在，无需重复添加')
      return
    }
    ElMessage.error('操作失败：' + (e?.response?.data?.detail || e?.message || e))
  }
}

onMounted(async () => {
  const initToken = initGuard.next()
  if (!devices.devices.length) {
    try { await devices.fetchDevices() } catch { /* ignored */ }
  }
  if (!initGuard.isCurrent(initToken)) return
  await reloadLog()
  hasMounted = true
})

onActivated(() => {
  if (!hasMounted) return
  reloadLog()
})
</script>

<style scoped lang="scss">
.ng-querylog {
  padding: 0;
}

.ql-toolbar {
  margin-bottom: 8px;
}

.log-hint {
  margin-bottom: 12px;
  font-size: 12px;
  color: var(--ink-400);
}

.ql-table {
  margin-top: 4px;
}

.domain-code {
  font-family: Consolas, Menlo, monospace;
  font-size: 12.5px;
  color: var(--ink-900);
}

.card-list {
  margin-top: 10px;
}

.ellipsis {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
</style>
