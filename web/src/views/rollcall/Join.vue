<template>
  <div class="join">
    <div class="hero">
      <div class="title">BYOD 点名签到</div>
      <div class="code">
        <span class="label">签到码</span>
        <span class="value">{{ sessionCode || '-' }}</span>
      </div>
      <div class="hint">固定学生必须登录后签到；临时签到仅限临时学生，允许重名。</div>
    </div>

    <UiCard>
      <el-tabs v-model="activeTab">
        <el-tab-pane label="固定学生" name="student">
          <div v-if="studentToken" class="student-panel">
            <div class="row">
              <el-tag type="success">已登录</el-tag>
              <span class="muted">学号：{{ studentProfile.student_id || '-' }}</span>
              <span class="muted">姓名：{{ studentProfile.name || '-' }}</span>
              <span class="muted">班级：{{ studentProfile.class_name || '-' }}</span>
            </div>
            <div class="row btn-row" style="margin-top: 12px">
              <UiButton variant="primary" class="primary-action" :loading="checkingIn" :disabled="!sessionCode" @click="doStudentCheckin">
                签到
              </UiButton>
              <UiButton :disabled="checkingIn" @click="logoutStudent">退出登录</UiButton>
            </div>
          </div>

          <el-form v-else label-position="top" class="login-form">
            <el-form-item label="学号">
              <el-input v-model="studentId" size="large" placeholder="例如：20260001" />
            </el-form-item>
            <el-form-item label="密码">
              <el-input v-model="studentPassword" size="large" type="password" show-password placeholder="默认与学号相同" />
            </el-form-item>
            <div class="row btn-row">
              <el-button type="primary" size="large" class="primary-action" :loading="loggingIn" @click="doStudentLogin">登录</el-button>
              <el-button text :disabled="loggingIn" @click="studentPassword = studentId">密码=学号</el-button>
            </div>
          </el-form>
        </el-tab-pane>

        <el-tab-pane label="临时学生" name="guest">
          <el-form label-position="top">
            <el-form-item label="姓名">
              <el-input v-model="guestName" size="large" placeholder="请输入姓名（允许重名）" maxlength="100" />
            </el-form-item>
            <div class="row btn-row">
              <el-button type="primary" size="large" class="primary-action" :loading="guestCheckingIn" :disabled="!guestName || !sessionCode" @click="doGuestCheckin">
                临时签到
              </el-button>
              <el-button text :disabled="guestCheckingIn" @click="guestName = ''">清空</el-button>
            </div>
            <div v-if="lastGuestId" class="muted" style="margin-top: 10px">
              本次临时签到 ID：{{ lastGuestId }}
            </div>
          </el-form>
        </el-tab-pane>
      </el-tabs>
    </UiCard>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { guestCheckin, studentCheckin, studentLogin } from '@/api/rollcallPublic'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'

const route = useRoute()

const activeTab = ref<'student' | 'guest'>('student')
const sessionCode = ref<string>('')

const studentId = ref('')
const studentPassword = ref('')
const loggingIn = ref(false)
const checkingIn = ref(false)

const guestName = ref('')
const guestCheckingIn = ref(false)
const lastGuestId = ref('')

const studentToken = ref(localStorage.getItem('student_token') || '')
const studentProfile = ref<{ student_id: string; name: string; class_name: string }>({
  student_id: localStorage.getItem('student_id') || '',
  name: localStorage.getItem('student_name') || '',
  class_name: localStorage.getItem('student_class_name') || ''
})

function loadCodeFromUrl() {
  const code = String(route.query.code || '').trim()
  sessionCode.value = code
}

watch(
  () => route.query.code,
  () => loadCodeFromUrl()
)

async function doStudentLogin() {
  const sid = studentId.value.trim()
  const pwd = studentPassword.value
  if (!sid || !pwd) {
    ElMessage.warning('请填写学号与密码')
    return
  }
  loggingIn.value = true
  try {
    const res = await studentLogin(sid, pwd)
    if (res.ok) {
      studentToken.value = res.token
      studentProfile.value = { student_id: res.student_id, name: res.name, class_name: res.class_name }
      localStorage.setItem('student_token', res.token)
      localStorage.setItem('student_id', res.student_id)
      localStorage.setItem('student_name', res.name || '')
      localStorage.setItem('student_class_name', res.class_name || '')
      ElMessage.success('登录成功')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    loggingIn.value = false
  }
}

async function doStudentCheckin() {
  if (!studentToken.value) return
  if (!sessionCode.value) {
    ElMessage.warning('缺少签到码')
    return
  }
  checkingIn.value = true
  try {
    const res = await studentCheckin(sessionCode.value, studentToken.value)
    if (res.ok) {
      ElMessage.success('签到成功')
    }
  } catch (e: any) {
    if (e?.status === 401) {
      logoutStudent()
    }
  } finally {
    checkingIn.value = false
  }
}

async function doGuestCheckin() {
  if (!sessionCode.value) {
    ElMessage.warning('缺少签到码')
    return
  }
  const name = guestName.value.trim()
  if (!name) {
    ElMessage.warning('请填写姓名')
    return
  }
  guestCheckingIn.value = true
  try {
    const res = await guestCheckin(sessionCode.value, name)
    if (res.ok) {
      lastGuestId.value = String(res.guest_identity_id || '')
      ElMessage.success('临时签到成功')
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  } finally {
    guestCheckingIn.value = false
  }
}

function logoutStudent() {
  studentToken.value = ''
  studentProfile.value = { student_id: '', name: '', class_name: '' }
  localStorage.removeItem('student_token')
  localStorage.removeItem('student_id')
  localStorage.removeItem('student_name')
  localStorage.removeItem('student_class_name')
}

onMounted(() => {
  loadCodeFromUrl()
  if (sessionCode.value) {
    // 默认优先固定学生
    activeTab.value = 'student'
  }
})
</script>

<style scoped lang="scss">
.join {
  max-width: 720px;
  margin: 0 auto;
  padding: 18px 12px;
}

.hero {
  padding: 18px 14px;
  border: 1px solid var(--border-color);
  border-radius: 12px;
  background: var(--bg-panel);
  margin-bottom: 14px;
}

.title {
  font-size: 18px;
  font-weight: 700;
  color: var(--text-primary);
}

.code {
  margin-top: 10px;
  display: flex;
  gap: 10px;
  align-items: baseline;
}

.code .label {
  color: var(--text-muted);
}

.code .value {
  font-size: 26px;
  letter-spacing: 2px;
  font-weight: 800;
  color: var(--accent);
}

.hint {
  margin-top: 8px;
  color: var(--text-muted);
  font-size: 13px;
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

.login-form {
  max-width: 420px;
}

@media (max-width: 900px) {
  .join {
    padding: 12px 10px;
  }

  .hero {
    padding: 16px 14px;
  }

  .title {
    font-size: 20px;
  }

  .code .value {
    font-size: 30px;
  }

  .login-form {
    max-width: none;
  }

  /* 大点按目标，主操作按钮占满整行更易点 */
  .btn-row .primary-action {
    flex: 1;
    min-width: 0;
  }
}
</style>
