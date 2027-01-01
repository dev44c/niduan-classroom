<template>
  <div class="sync-providers-page">
    <UiCard>
      <template #header>
        <div class="card-hd" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;width:100%">
          <span>持久化同步策略</span>
          <UiButton variant="default" size="sm" :loading="loading" @click="loadProviders">
            <template #icon><UiIcon name="refresh" :size="14" /></template>
          </UiButton>
        </div>
      </template>

      <el-alert type="info" :closable="false" style="margin-bottom: 16px">
        以下功能会在客户端连接（或重连）时自动下发到设备。关闭某项后，该功能不再自动同步，但不影响手动操作。
      </el-alert>

      <!-- 移动端卡片 -->
      <div v-if="isMobile" v-loading="loading" class="provider-card-list">
        <MobileListCard v-for="row in providers" :key="row.name">
          <template #title>
            <el-tag :type="row.enabled ? 'success' : 'info'" size="small" effect="plain" style="margin-right: 6px">
              {{ row.priority }}
            </el-tag>
            {{ providerLabel(row.name) }}
          </template>
          <template #status>
            <el-switch
              v-model="row.enabled"
              @change="(val: boolean) => handleToggle(row.name, val)"
              :loading="toggleLoading[row.name]"
              active-text="启用"
              inactive-text="禁用"
              inline-prompt
            />
          </template>
          <template #meta>
            <el-tag size="small" effect="plain">{{ row.name.split('.')[0] }}</el-tag>
            <span>{{ providerDesc(row.name) }}</span>
          </template>
        </MobileListCard>
        <el-empty v-if="!providers.length && !loading" description="暂无 Provider" :image-size="60" />
      </div>

      <el-table v-else :data="providers" v-loading="loading" stripe style="width: 100%">
        <el-table-column prop="name" label="Provider" min-width="200">
          <template #default="{ row }">
            <div class="provider-name">
              <el-tag :type="row.enabled ? 'success' : 'info'" size="small" effect="plain">
                {{ row.priority }}
              </el-tag>
              <span class="name-text">{{ providerLabel(row.name) }}</span>
            </div>
            <div class="provider-desc">{{ providerDesc(row.name) }}</div>
          </template>
        </el-table-column>

        <el-table-column label="模块" width="140">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ row.name.split('.')[0] }}</el-tag>
          </template>
        </el-table-column>

        <el-table-column label="去重键" width="200">
          <template #default="{ row }">
            <span v-if="row.dedup_keys.length === 0" class="text-muted">始终同步</span>
            <el-tag v-for="(k, i) in row.dedup_keys" :key="i" size="small" type="warning" effect="plain" style="margin: 2px">
              {{ k.join(':') }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="120" align="center">
          <template #default="{ row }">
            <el-switch
              v-model="row.enabled"
              @change="(val: boolean) => handleToggle(row.name, val)"
              :loading="toggleLoading[row.name]"
              active-text="启用"
              inactive-text="禁用"
              inline-prompt
            />
          </template>
        </el-table-column>
      </el-table>
    </UiCard>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { getSyncProviders, toggleSyncProvider, type SyncProvider } from '@/api/syncProviders'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import MobileListCard from '@/components/common/MobileListCard.vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiIcon from '@/components/ui/UiIcon.vue'

const isMobile = useIsMobile(900)
const providers = ref<SyncProvider[]>([])
const loading = ref(false)
const toggleLoading = reactive<Record<string, boolean>>({})

const LABELS: Record<string, string> = {
  'classroom.app_policy': '应用管控策略',
  'sysctl.volume_lock': '音量锁定',
  'classroom.lock_screen': '锁屏状态',
  'classroom.input_lock': '键鼠锁定',
  'classroom.process_protection': '进程保护',
  'filemanager.locks': '文件管控（锁定与拦截）',
  'syspolicy.settings': '设置页可见性',
  'classroom.checkin': '课堂签到',
  'student_toolbar': '学生工具栏',
  'screenbroadcast': '屏幕广播',
  'updater.auto_update': '自动更新',
}

const DESCS: Record<string, string> = {
  'classroom.app_policy': '推送进程黑白名单策略并立即执行',
  'sysctl.volume_lock': '恢复音量锁定（固定音量/静音）',
  'classroom.lock_screen': '恢复锁屏覆盖层',
  'classroom.input_lock': '恢复键盘/鼠标锁定',
  'classroom.process_protection': '恢复进程保护（禁止关闭+自动重启）',
  'filemanager.locks': '推送文件锁定列表与文件拦截规则/例外目录',
  'syspolicy.settings': '恢复 Windows 设置页可见性策略',
  'classroom.checkin': '恢复课堂签到弹窗',
  'student_toolbar': '恢复工具栏显示/隐藏状态和配置',
  'screenbroadcast': '迟到学生自动加入当前屏幕广播',
  'updater.auto_update': '版本较旧时自动下发更新',
}

function providerLabel(name: string): string {
  return LABELS[name] || name
}

function providerDesc(name: string): string {
  return DESCS[name] || ''
}

const providersGuard = createLatestRequest()

async function loadProviders() {
  const token = providersGuard.next()
  loading.value = true
  try {
    const res = await getSyncProviders()
    if (!providersGuard.isCurrent(token)) return
    providers.value = res.providers
  } catch {
    if (!providersGuard.isCurrent(token)) return
    ElMessage.error('加载失败')
  } finally {
    if (providersGuard.isCurrent(token)) loading.value = false
  }
}

async function handleToggle(name: string, enabled: boolean) {
  toggleLoading[name] = true
  try {
    await toggleSyncProvider(name, enabled)
    ElMessage.success(`${providerLabel(name)} 已${enabled ? '启用' : '禁用'}`)
  } catch {
    // revert
    const p = providers.value.find(p => p.name === name)
    if (p) p.enabled = !enabled
    ElMessage.error('操作失败')
  } finally {
    toggleLoading[name] = false
  }
}

onMounted(() => {
  loadProviders()
})
</script>

<style scoped lang="scss">
.sync-providers-page {
  padding: 0;
}

.provider-name {
  display: flex;
  align-items: center;
  gap: 8px;

  .name-text {
    font-weight: 500;
  }
}

.provider-desc {
  color: var(--ink-400);
  font-size: 12px;
  margin-top: 4px;
  margin-left: 42px;
}

.text-muted {
  color: var(--ink-400);
  font-size: 12px;
}
</style>
