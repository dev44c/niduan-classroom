<template>
  <div class="announce-page">
    <!-- 全局公告栏开关 -->
    <UiCard class="board-toggle-card">
      <div class="board-toggle-row">
        <div class="board-toggle-info">
          <span class="board-toggle-title">客户端桌面公告窗口</span>
          <span class="board-toggle-desc">
            全局控制所有学生端桌面上的公告窗口显示/隐藏，作用于整个窗口而非单条公告。
          </span>
        </div>
        <el-switch
          v-model="boardVisible"
          :loading="boardSwitching"
          :disabled="boardLoading || boardSwitching"
          active-text="显示"
          inactive-text="隐藏"
          inline-prompt
          style="--el-switch-on-color: var(--good); --el-switch-off-color: var(--ink-400)"
          @change="onBoardVisibleChange"
        />
      </div>
    </UiCard>

    <!-- 发布公告 -->
    <UiCard class="publish-card" style="margin-top: 16px">
      <template #header>
        <span style="font-weight: 600">发布公告</span>
      </template>
      <el-form :inline="false" label-position="top">
        <el-form-item label="标题（可选）">
          <el-input v-model="form.title" placeholder="输入公告标题" maxlength="100" show-word-limit />
        </el-form-item>
        <el-form-item label="内容" required>
          <el-input
            v-model="form.message"
            type="textarea"
            :rows="4"
            placeholder="输入公告内容"
            maxlength="2000"
            show-word-limit
          />
        </el-form-item>
        <el-form-item>
          <div style="display: flex; align-items: center; gap: 12px">
            <el-select v-model="form.level" style="width: 120px">
              <el-option label="信息" value="info" />
              <el-option label="警告" value="warning" />
              <el-option label="错误" value="error" />
              <el-option label="成功" value="success" />
            </el-select>
            <UiButton variant="primary" :disabled="!form.message.trim()" :loading="publishing" @click="publish">
              发布公告
            </UiButton>
          </div>
        </el-form-item>
      </el-form>
    </UiCard>

    <!-- 公告列表 -->
    <UiCard style="margin-top: 16px">
      <template #header>
        <div class="card-hd" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;width:100%">
          <span style="font-weight: 600">公告列表</span>
          <div style="display: flex; align-items: center; gap: 8px">
            <el-select v-model="visFilter" size="small" style="width: 110px" @change="loadList">
              <el-option label="全部" value="" />
              <el-option label="可见" value="visible" />
              <el-option label="已隐藏" value="hidden" />
            </el-select>
            <UiButton size="sm" :loading="listLoading" @click="loadList">刷新</UiButton>
          </div>
        </div>
      </template>

      <div v-if="items.length === 0 && !listLoading" class="empty-hint">暂无公告</div>

      <div v-for="item in items" :key="item.announce_id" class="ann-card">
        <!-- 左色条 -->
        <div class="ann-stripe" :style="{ backgroundColor: levelColor(item.level) }" />

        <div class="ann-body">
          <!-- 头部 -->
          <div class="ann-header">
            <div class="ann-meta">
              <span v-if="item.title" class="ann-title">{{ item.title }}</span>
              <el-tag size="small" :type="levelTagType(item.level)" style="margin-left: 6px">{{ item.level }}</el-tag>
              <span class="ann-time">{{ item.sender }} · {{ item.created_at?.slice(0, 16) }}</span>
              <el-tag v-if="item.visibility === 'hidden'" size="small" type="warning" style="margin-left: 6px">已隐藏</el-tag>
            </div>
            <div class="ann-actions">
              <UiButton variant="text" size="sm" @click="openEdit(item)">编辑</UiButton>
              <UiButton v-if="item.visibility === 'visible'" variant="text" size="sm" @click="setVisibility(item, 'hidden')">隐藏</UiButton>
              <UiButton v-if="item.visibility === 'hidden'" variant="text" size="sm" @click="setVisibility(item, 'visible')">恢复</UiButton>
              <UiButton variant="text" size="sm" style="color: var(--bad)" @click="doDelete(item)">删除</UiButton>
              <UiButton variant="text" size="sm" @click="toggleExpand(item.announce_id)">
                {{ expandedId === item.announce_id ? '收起' : '已读详情' }}
              </UiButton>
            </div>
          </div>

          <!-- 内容预览 -->
          <div class="ann-message">{{ item.message }}</div>

          <!-- 已读进度条：分母为学生名册总数（未签到的学生也计入分母） -->
          <div class="ann-progress">
            <UiProgressBar
              :value="item.total_students > 0 ? Math.round(item.read_count / item.total_students * 100) : 0"
              :stroke-width="16"
              text-inside
              :color="progressColor(item)"
              style="flex: 1"
            />
            <span class="ann-progress-text">{{ item.read_count }} / {{ item.total_students }} 已读</span>
          </div>

          <!-- 展开的已读详情：按学生名册分为已读/未读两个 tab -->
          <div v-if="expandedId === item.announce_id" class="ann-receipts" v-loading="receiptsLoading">
            <el-tabs v-model="activeDetailTab">
              <el-tab-pane name="read">
                <template #label>
                  <span>已读 <el-tag size="small" type="success" style="margin-left: 4px">{{ studentStatus.read.length }}</el-tag></span>
                </template>
                <el-table :data="studentStatus.read" size="small" stripe empty-text="暂无已读学生" style="width: 100%">
                  <el-table-column label="学生" min-width="160">
                    <template #default="{ row }">
                      <span style="font-weight: 500">{{ row.student_name || row.student_id }}</span>
                      <span style="color: var(--ink-400); margin-left: 6px">({{ row.student_id }})</span>
                    </template>
                  </el-table-column>
                  <el-table-column v-if="!isMobile" prop="class_name" label="班级" width="140" />
                  <el-table-column label="已读时间" :width="isMobile ? 120 : 170">
                    <template #default="{ row }">
                      <span style="color: var(--good)">{{ row.read_at || '—' }}</span>
                    </template>
                  </el-table-column>
                </el-table>
              </el-tab-pane>
              <el-tab-pane name="unread">
                <template #label>
                  <span>未读 <el-tag size="small" type="warning" style="margin-left: 4px">{{ studentStatus.unread.length }}</el-tag></span>
                </template>
                <el-table :data="studentStatus.unread" size="small" stripe empty-text="全员已读" style="width: 100%">
                  <el-table-column label="学生" min-width="160">
                    <template #default="{ row }">
                      <span style="font-weight: 500">{{ row.student_name || row.student_id }}</span>
                      <span style="color: var(--ink-400); margin-left: 6px">({{ row.student_id }})</span>
                    </template>
                  </el-table-column>
                  <el-table-column v-if="!isMobile" prop="class_name" label="班级" width="140" />
                </el-table>
              </el-tab-pane>
              <el-tab-pane name="devices">
                <template #label>
                  <span>设备明细 <el-tag size="small" type="info" style="margin-left: 4px">{{ receipts.length }}</el-tag></span>
                </template>
                <el-table :data="receipts" size="small" stripe empty-text="暂无回执" style="width: 100%">
                  <el-table-column label="学生 / 设备" min-width="180">
                    <template #default="{ row }">
                      <span v-if="row.student_name">{{ row.student_name }} <span style="color: var(--ink-400)">({{ row.device_id }})</span></span>
                      <span v-else>{{ row.device_id }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column v-if="!isMobile" prop="delivered_at" label="投递时间" width="170" />
                  <el-table-column label="已读时间" :width="isMobile ? 120 : 170">
                    <template #default="{ row }">
                      <span v-if="row.read_at" style="color: var(--good)">{{ row.read_at }}</span>
                      <span v-else style="color: var(--ink-400)">未读</span>
                    </template>
                  </el-table-column>
                </el-table>
              </el-tab-pane>
            </el-tabs>
          </div>
        </div>
      </div>
    </UiCard>

    <!-- 编辑公告对话框 -->
    <el-dialog v-model="editDialogVisible" title="编辑公告" width="600px">
      <el-form label-position="top">
        <el-form-item label="标题">
          <el-input v-model="editForm.title" placeholder="标题（可选）" maxlength="100" show-word-limit />
        </el-form-item>
        <el-form-item label="内容" required>
          <el-input
            v-model="editForm.message"
            type="textarea"
            :rows="5"
            placeholder="公告内容"
            maxlength="2000"
            show-word-limit
          />
        </el-form-item>
        <el-form-item label="级别">
          <el-select v-model="editForm.level" style="width: 140px">
            <el-option label="信息" value="info" />
            <el-option label="警告" value="warning" />
            <el-option label="错误" value="error" />
            <el-option label="成功" value="success" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="editSaving" :disabled="!editForm.message.trim()" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import { UiProgressBar } from '@/components/ui'

const isMobile = useIsMobile(900)
import {
  createAnnounce,
  updateAnnounce,
  listAnnouncements,
  updateAnnounceVisibility,
  deleteAnnounce,
  getAnnounceReceipts,
  getAnnounceBoardVisibility,
  setAnnounceBoardVisibility,
  type AnnounceItem,
  type AnnounceReceiptItem,
  type AnnounceStudentStatus,
  type AnnounceLevel,
  type AnnounceVisibility,
} from '@/api/announce'

// ── 发布 ──
const form = ref({ title: '', message: '', level: 'info' as AnnounceLevel })
const publishing = ref(false)

async function publish() {
  const msg = form.value.message.trim()
  if (!msg) { ElMessage.warning('请输入公告内容'); return }
  publishing.value = true
  try {
    const res = await createAnnounce({
      title: form.value.title.trim(),
      message: msg,
      level: form.value.level,
    })
    if (res.ok) {
      ElMessage.success('公告已发布')
      form.value = { title: '', message: '', level: 'info' }
      await loadList()
    } else {
      ElMessage.error(res.error || '发布失败')
    }
  } catch { ElMessage.error('发布失败') }
  finally { publishing.value = false }
}

// ── 列表 ──
const items = ref<AnnounceItem[]>([])
const listLoading = ref(false)
const visFilter = ref('')

const listGuard = createLatestRequest()

async function loadList() {
  const token = listGuard.next()
  listLoading.value = true
  try {
    const res = await listAnnouncements(100, visFilter.value)
    if (!listGuard.isCurrent(token)) return
    if (res.ok) items.value = res.items || []
  } catch {
    if (!listGuard.isCurrent(token)) return
    ElMessage.error('加载列表失败')
  } finally {
    if (listGuard.isCurrent(token)) listLoading.value = false
  }
}

// ── 可见性 ──
async function setVisibility(item: AnnounceItem, vis: AnnounceVisibility) {
  try {
    const res = await updateAnnounceVisibility(item.announce_id, vis)
    if (res.ok) {
      ElMessage.success(vis === 'hidden' ? '已隐藏' : '已恢复')
      await loadList()
    }
  } catch { ElMessage.error('操作失败') }
}

async function doDelete(item: AnnounceItem) {
  try {
    await ElMessageBox.confirm('确定要删除这条公告吗？删除后学生端将看不到此公告。', '确认删除', { type: 'warning' })
  } catch { return }
  try {
    const res = await deleteAnnounce(item.announce_id)
    if (res.ok) {
      ElMessage.success('已删除')
      await loadList()
    }
  } catch { ElMessage.error('删除失败') }
}

// ── 编辑公告 ──
const editDialogVisible = ref(false)
const editSaving = ref(false)
const editForm = ref({ announce_id: '', title: '', message: '', level: 'info' as AnnounceLevel })

function openEdit(item: AnnounceItem) {
  editForm.value = {
    announce_id: item.announce_id,
    title: item.title || '',
    message: item.message || '',
    level: item.level || 'info',
  }
  editDialogVisible.value = true
}

async function saveEdit() {
  const msg = editForm.value.message.trim()
  if (!msg) { ElMessage.warning('请输入公告内容'); return }
  editSaving.value = true
  try {
    const res = await updateAnnounce(editForm.value.announce_id, {
      title: editForm.value.title.trim(),
      message: msg,
      level: editForm.value.level,
    })
    if (res.ok) {
      ElMessage.success('公告已更新')
      editDialogVisible.value = false
      await loadList()
    }
  } catch { ElMessage.error('更新失败') }
  finally { editSaving.value = false }
}

// ── 已读明细（手风琴展开） ──
const expandedId = ref('')
const receipts = ref<AnnounceReceiptItem[]>([])
const studentStatus = ref<AnnounceStudentStatus>({ read: [], unread: [] })
const receiptsLoading = ref(false)
const activeDetailTab = ref<'read' | 'unread' | 'devices'>('read')

const receiptsGuard = createLatestRequest()

async function toggleExpand(aid: string) {
  if (expandedId.value === aid) {
    receiptsGuard.invalidate()
    receiptsLoading.value = false
    expandedId.value = ''
    return
  }
  const token = receiptsGuard.next()
  expandedId.value = aid
  activeDetailTab.value = 'read'
  receiptsLoading.value = true
  try {
    const res = await getAnnounceReceipts(aid, 1000)
    if (!receiptsGuard.isCurrent(token)) return
    if (res.ok) {
      receipts.value = res.receipts || []
      studentStatus.value = res.student_status || { read: [], unread: [] }
    }
  } catch {
    if (!receiptsGuard.isCurrent(token)) return
    ElMessage.error('加载回执失败')
  } finally {
    if (receiptsGuard.isCurrent(token)) receiptsLoading.value = false
  }
}

// ── 辅助 ──
function levelColor(level: string) {
  return { info: '#3b82f6', warning: '#f59e0b', error: '#ef4444', success: '#22c55e' }[level] || '#3b82f6'
}
function levelTagType(level: string) {
  return { error: 'danger', warning: 'warning', success: 'success' }[level] as any || 'info'
}
function progressColor(item: AnnounceItem) {
  if (!item.total_students || item.total_students === 0) return 'var(--ink-400)'
  const ratio = item.read_count / item.total_students
  if (ratio >= 0.8) return 'var(--good)'
  if (ratio >= 0.5) return 'var(--warning)'
  return 'var(--bad)'
}

// ── 全局公告栏开关 ──
const boardVisible = ref(true)
const boardLoading = ref(false)
const boardSwitching = ref(false)

async function loadBoardVisibility() {
  boardLoading.value = true
  try {
    const res = await getAnnounceBoardVisibility()
    if (res.ok) boardVisible.value = !!res.visible
  } catch {
    // 静默失败：保持默认显示
  } finally {
    boardLoading.value = false
  }
}

async function onBoardVisibleChange(val: string | number | boolean) {
  const want = !!val
  boardSwitching.value = true
  try {
    const res = await setAnnounceBoardVisibility(want)
    if (res.ok) {
      ElMessage.success(want ? '已通知全部客户端显示公告窗口' : '已通知全部客户端隐藏公告窗口')
      boardVisible.value = !!res.visible
    } else {
      // 回滚
      boardVisible.value = !want
      ElMessage.error('操作失败')
    }
  } catch {
    boardVisible.value = !want
    ElMessage.error('操作失败')
  } finally {
    boardSwitching.value = false
  }
}

onMounted(() => {
  loadList()
  loadBoardVisibility()
})
</script>

<style scoped>
.announce-page {
  max-width: 960px;
  margin: 0 auto;
  padding: 16px;
}
.publish-card :deep(.ui-card__bd) {
  padding-bottom: 8px;
}
.board-toggle-card :deep(.ui-card__bd) {
  padding: 14px 18px;
}
.board-toggle-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}
.board-toggle-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1;
  min-width: 240px;
}
.board-toggle-title {
  font-weight: 600;
  font-size: 15px;
}
.board-toggle-desc {
  color: var(--ink-400);
  font-size: 12px;
  line-height: 1.5;
}
.empty-hint {
  text-align: center;
  color: var(--ink-400);
  padding: 40px 0;
}

/* ── 公告卡片 ── */
.ann-card {
  display: flex;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  overflow: hidden;
  margin-bottom: 12px;
  transition: box-shadow 0.2s;
}
.ann-card:hover {
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}
.ann-stripe {
  width: 4px;
  flex-shrink: 0;
}
.ann-body {
  flex: 1;
  padding: 12px 16px;
  min-width: 0;
}
.ann-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
  flex-wrap: wrap;
}
.ann-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
.ann-title {
  font-weight: 600;
  font-size: 15px;
}
.ann-time {
  color: var(--ink-400);
  font-size: 12px;
  margin-left: 8px;
}
.ann-actions {
  display: flex;
  gap: 2px;
  flex-shrink: 0;
}
.ann-message {
  margin-top: 8px;
  color: var(--ink-600);
  font-size: 14px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}
.ann-progress {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
}
.ann-progress-text {
  font-size: 12px;
  color: var(--ink-400);
  white-space: nowrap;
}
.ann-receipts {
  margin-top: 12px;
  border-top: 1px solid var(--el-border-color-lighter, #ebeef5);
  padding-top: 12px;
}

@media (max-width: 900px) {
  .announce-page {
    padding: 12px;
  }

  /* 公告操作按钮在窄屏换行不挤压 */
  .ann-actions {
    flex-wrap: wrap;
    width: 100%;
  }

  .ann-header {
    flex-direction: column;
    align-items: stretch;
  }

  .ann-progress {
    flex-wrap: wrap;
    gap: 6px;
  }
}
</style>
