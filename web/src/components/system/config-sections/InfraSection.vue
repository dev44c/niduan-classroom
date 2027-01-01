<template>
  <div class="infra-section">
    <el-alert
      type="warning"
      :closable="false"
      show-icon
      title="本页改动需重启服务器后生效"
      description="保存后请到系统设置页点击「重启服务器」使其生效。"
      style="margin-bottom: 16px"
    />

    <el-skeleton v-if="loading" :rows="6" animated />
    <template v-else>
      <el-card shadow="never" class="cfg-group">
        <template #header><span>服务监听 (server)</span></template>
        <el-form label-width="160px">
          <el-form-item label="监听地址 (host)">
            <el-input v-model="form.host" style="width: 320px" placeholder="如 0.0.0.0" />
          </el-form-item>
          <el-form-item label="端口 (port)">
            <el-input-number v-model="form.port" :min="1" :max="65535" />
          </el-form-item>
          <el-form-item label="CORS 允许来源">
            <el-select
              v-model="form.cors_allowed_origins"
              multiple
              filterable
              allow-create
              default-first-option
              placeholder="输入完整来源回车添加，如 https://host:port"
              style="width: 100%; max-width: 520px"
            />
          </el-form-item>
          <el-form-item label="进程守护 (supervised_by)">
            <el-select v-model="form.supervised_by" style="width: 220px">
              <el-option v-for="s in SUPERVISORS" :key="s" :label="s" :value="s" />
            </el-select>
          </el-form-item>
        </el-form>
      </el-card>

      <el-card shadow="never" class="cfg-group">
        <template #header><span>启动检查 (startup)</span></template>
        <el-form label-width="160px">
          <el-form-item label="严格模式 (strict)">
            <el-switch v-model="form.startup.strict" />
            <span class="cfg-hint">检查失败即拒绝启动</span>
          </el-form-item>
          <el-form-item label="检查端口冲突">
            <el-switch v-model="form.startup.check_port_conflict" />
          </el-form-item>
          <el-form-item label="检查数据目录可写">
            <el-switch v-model="form.startup.check_data_dir_writable" />
          </el-form-item>
        </el-form>
      </el-card>

      <div class="save-bar">
        <el-button type="primary" :loading="saving" @click="save">保存基础设施设置</el-button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { getServerInfraCfg, setServerInfraCfg, type ServerInfraCfgResponse } from '@/api/system'

const SUPERVISORS = ['auto', 'none', 'systemd', 'nssm', 'supervisord', 'pm2', 'docker']

function errMsg(e: any, fallback: string): string {
  return e?.response?.data?.detail || e?.message || fallback
}

const loading = ref(false)
const saving = ref(false)

const form = reactive({
  host: '0.0.0.0',
  port: 8080,
  cors_allowed_origins: [] as string[],
  supervised_by: 'auto',
  startup: {
    strict: false,
    check_port_conflict: true,
    check_data_dir_writable: true,
  },
})

function applyResponse(r: ServerInfraCfgResponse) {
  form.host = r.host
  form.port = r.port
  form.cors_allowed_origins = [...(r.cors_allowed_origins || [])]
  form.supervised_by = r.supervised_by
  form.startup.strict = r.startup.strict
  form.startup.check_port_conflict = r.startup.check_port_conflict
  form.startup.check_data_dir_writable = r.startup.check_data_dir_writable
}

async function load() {
  loading.value = true
  try {
    applyResponse(await getServerInfraCfg())
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加载基础设施设置失败'))
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const payload = {
      host: form.host,
      port: form.port,
      cors_allowed_origins: [...form.cors_allowed_origins],
      supervised_by: form.supervised_by,
      startup: { ...form.startup },
    }
    applyResponse(await setServerInfraCfg(payload))
    ElMessage.warning('已保存，重启服务器后生效（可在系统设置页点“重启服务器”）')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.infra-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cfg-group :deep(.el-card__header) {
  font-weight: 600;
}

.cfg-hint {
  margin-left: 8px;
  color: var(--text-secondary);
  font-size: 12px;
}

.save-bar {
  position: sticky;
  bottom: 0;
  padding: 8px 0;
  background: var(--el-bg-color, #fff);
}
</style>
