<template>
  <div v-if="shouldShowBanner" class="wv2-notice-bar" role="status">
    <div class="wv2-notice-main">
      <el-icon class="wv2-notice-ic"><WarningFilled /></el-icon>
      <span class="wv2-notice-text">
        检测到 <strong>{{ missingOnlineDevices.length }}</strong> 台在线设备未安装
        <strong>WebView2 运行时</strong>，已自动降级为 Python 自绘窗口（商城/聊天/考试等复杂界面流畅度受限；如暂不部署仍可保持兼容运行）。
      </span>
    </div>
    <div class="wv2-notice-actions">
      <el-button size="small" type="warning" plain @click="dialogVisible = true">
        查看详情与部署说明
      </el-button>
      <el-button
        v-if="allowSelect"
        size="small"
        plain
        @click="handleSelectMissing"
      >
        选中这 {{ missingOnlineDevices.length }} 台
      </el-button>
      <el-button
        size="small"
        text
        title="本次会话内收起提示"
        @click="dismissed = true"
      >
        收起
      </el-button>
    </div>
  </div>

  <el-dialog
    v-model="dialogVisible"
    title="学生端运行环境说明（WebView2 运行时）"
    width="680px"
    append-to-body
    class="wv2-env-dialog"
  >
    <div class="wv2-doc-cards">
      <div class="wv2-doc-card info">
        <div class="wv2-doc-title">可选择暂不部署（自动兼容降级）</div>
        <p>
          WebView2 属于学生端<strong>推荐运行环境</strong>而非硬性阻断依赖。未安装该环境的设备会自动降级为传统 Python 自绘窗口，
          日常课堂锁屏、收发文件、屏幕广播、监看、点名与考试等基础功能均可正常运行，仅在积分商城、聊天、复杂动效弹窗等页面上流畅度与视觉效果有所下降。
        </p>
      </div>
      <div class="wv2-doc-card recommend">
        <div class="wv2-doc-title">推荐：在学生机系统级静默安装一次即可</div>
        <p>
          只需将微软官方离线安装包 <code>{{ WEBVIEW2_INSTALLER_FILENAME }}</code>（可放置在服务端/工具目录
          <code>tools/webview2/</code> 或从微软官网下载）在学生机以管理员/SYSTEM 权限静默执行一次；
          若使用 <code>install_service.bat</code> 装机且 <code>tools\webview2\</code> 下存在该安装包，将自动完成安装。
          已运行的学生端安装后约 <strong>60 秒内自动切换</strong>为 WebView2，无需重启客户端。
        </p>
        <div class="wv2-cmd-row">
          <code class="wv2-cmd-code">{{ WEBVIEW2_SILENT_INSTALL_CMD }}</code>
          <el-button size="small" type="primary" plain @click="copySilentCmd">复制命令</el-button>
        </div>
      </div>
    </div>

    <div class="wv2-list-head">
      <span>
        受影响设备（在线 {{ missingOnlineDevices.length }} 台<template v-if="missingOfflineCount > 0">，离线 {{ missingOfflineCount }} 台</template>）
      </span>
    </div>

    <el-table :data="allMissingDevices" size="small" max-height="280" style="width: 100%">
      <el-table-column label="设备" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          {{ deviceDisplayName(row) }}
        </template>
      </el-table-column>
      <el-table-column prop="ip" label="IP" width="125">
        <template #default="{ row }">{{ row.ip || '-' }}</template>
      </el-table-column>
      <el-table-column label="班级/分组" width="110" show-overflow-tooltip>
        <template #default="{ row }">{{ row.group_name || '未分组' }}</template>
      </el-table-column>
      <el-table-column label="在线" width="70">
        <template #default="{ row }">
          <el-tag :type="row.online ? 'success' : 'info'" size="small">
            {{ row.online ? '在线' : '离线' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="当前界面模式" width="110">
        <template #default>
          <el-tag type="warning" size="small" effect="plain">Python 自绘</el-tag>
        </template>
      </el-table-column>
    </el-table>

    <template #footer>
      <el-button @click="copySilentCmd">复制静默安装命令</el-button>
      <el-button
        v-if="allowSelect && missingOnlineDevices.length > 0"
        type="primary"
        @click="handleSelectMissingAndClose"
      >
        选中在线缺失设备 ({{ missingOnlineDevices.length }})
      </el-button>
      <el-button @click="dialogVisible = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { WarningFilled } from '@element-plus/icons-vue'
import { deviceDisplayName } from '@/api/devices'
import {
  isWebView2Missing,
  WEBVIEW2_INSTALLER_FILENAME,
  WEBVIEW2_SILENT_INSTALL_CMD,
} from '@/utils/webview2Status'

export interface WebView2DeviceItem {
  id: string
  name?: string
  ip?: string
  group_name?: string
  online: boolean
  bound_student_name?: string
  webview2_available?: boolean | null
  webview2_version?: string
  ui_mode?: string
  ui_fallback_reason?: string
}

const props = withDefaults(
  defineProps<{
    devices: WebView2DeviceItem[]
    allowSelect?: boolean
  }>(),
  { allowSelect: false },
)

const emit = defineEmits<{
  (e: 'select-missing', deviceIds: string[]): void
}>()

const dismissed = ref(false)
const dialogVisible = ref(false)

const missingOnlineDevices = computed(() =>
  props.devices.filter(d => d.online && isWebView2Missing(d)),
)
const allMissingDevices = computed(() =>
  props.devices
    .filter(d => isWebView2Missing(d))
    .slice()
    .sort((a, b) => Number(b.online) - Number(a.online)),
)
const missingOfflineCount = computed(
  () => allMissingDevices.value.length - missingOnlineDevices.value.length,
)
const shouldShowBanner = computed(
  () => !dismissed.value && missingOnlineDevices.value.length > 0,
)

function handleSelectMissing() {
  emit('select-missing', missingOnlineDevices.value.map(d => d.id))
}

function handleSelectMissingAndClose() {
  handleSelectMissing()
  dialogVisible.value = false
}

async function copySilentCmd() {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(WEBVIEW2_SILENT_INSTALL_CMD)
    } else {
      const ta = document.createElement('textarea')
      ta.value = WEBVIEW2_SILENT_INSTALL_CMD
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    ElMessage.success('已复制静默安装命令')
  } catch {
    ElMessage.info(`请手工复制命令：${WEBVIEW2_SILENT_INSTALL_CMD}`)
  }
}
</script>

<style scoped lang="scss">
.wv2-notice-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--el-color-warning, #e6a23c) 38%, transparent);
  background: color-mix(in srgb, var(--el-color-warning, #e6a23c) 10%, transparent);
}

.wv2-notice-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1 1 320px;
}

.wv2-notice-ic {
  color: var(--el-color-warning, #e6a23c);
  font-size: 16px;
  flex-shrink: 0;
}

.wv2-notice-text {
  font-size: 13px;
  line-height: 1.45;
  color: var(--el-text-color-primary);
}

.wv2-notice-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.wv2-doc-cards {
  display: grid;
  grid-template-columns: 1fr;
  gap: 10px;
  margin-bottom: 14px;
}

.wv2-doc-card {
  padding: 11px 13px;
  border-radius: 8px;
  border: 1px solid var(--el-border-color-lighter);
  background: var(--el-fill-color-blank);
  font-size: 13px;
  line-height: 1.55;

  p {
    margin: 4px 0 0;
    color: var(--el-text-color-regular);
  }

  code {
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--el-fill-color-light);
    font-family: Consolas, monospace;
    font-size: 12px;
  }

  &.recommend {
    border-color: color-mix(in srgb, var(--el-color-primary, #409eff) 32%, transparent);
    background: color-mix(in srgb, var(--el-color-primary, #409eff) 5%, transparent);
  }
}

.wv2-doc-title {
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.wv2-cmd-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
}

.wv2-cmd-code {
  background: transparent !important;
  padding: 0 !important;
  word-break: break-all;
}

.wv2-list-head {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
  color: var(--el-text-color-primary);
}
</style>
