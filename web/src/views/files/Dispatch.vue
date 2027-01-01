<template>
  <div class="dispatch-page">
    <UiCard class="dispatch-card">
      <template #header>
        <div class="card-hd">
          <div class="card-title-row">
            <span class="card-title">文件下发</span>
            <span class="card-subtitle">选择文件与目标设备，一键下发到学生端</span>
          </div>
          <div class="card-actions">
            <UiButton
              v-if="store.currentDispatchTask"
              @click="store.resetDispatch()"
            >
              重新选择
            </UiButton>
            <UiButton
              variant="primary"
              :disabled="!canDispatch"
              class="dispatch-btn"
              @click="handleDispatch"
            >
              <template #icon><el-icon><Upload /></el-icon></template>
              {{ dispatchButtonLabel }}
            </UiButton>
          </div>
        </div>
      </template>

      <!-- 模式切换 + 目标设备 -->
      <div class="mode-row">
        <UiSegmented
          v-model="store.dispatchMode"
          :options="modeOptions"
        />
        <div class="target-picker">
          <span class="target-label">目标设备</span>
          <DeviceSelector compact />
          <span v-if="selectedCount === 0" class="target-warn">未选择</span>
        </div>
      </div>

      <!-- 要下发的文件 -->
      <section class="form-block">
        <div class="block-header">
          <el-icon class="block-icon"><Document /></el-icon>
          <span class="block-label">要下发的文件</span>
          <span v-if="store.dispatchMode === 'upload' && uploadItemCount > 0"
                class="block-badge">
            已选 {{ uploadItemCount }} 个
          </span>
          <div v-if="store.dispatchMode === 'upload'" class="block-header-actions">
            <el-button type="primary" plain size="small" @click="openLibraryDialog">
              <el-icon><Files /></el-icon>
              从文件库选择{{ store.libraryTotal > 0 ? ` (${store.libraryTotal})` : '' }}
            </el-button>
          </div>
        </div>

        <div v-if="store.dispatchMode === 'upload'">
          <FileUploader
            v-model="store.dispatchFiles"
            :picked="uploaderPicked"
            :uploading="store.dispatchLoading"
            :progress="store.dispatchProgress"
            :stats="store.uploadStats"
            :disabled="store.dispatchLoading"
            :max-size="uploadMaxSize"
            multiple
            @remove-picked="store.removeLibraryPick"
            @clear-picked="store.clearLibraryPicks"
          />
          <div v-if="isMultipleFiles" class="block-hint warning">
            <el-icon><InfoFilled /></el-icon>
            多文件下发时不支持"解压"和"指定保存文件名"，其它设置对所有文件生效
          </div>
        </div>

        <div v-else-if="store.dispatchMode === 'url'" class="url-input-wrap">
          <el-input
            v-model="store.dispatchDirectUrl"
            placeholder="http:// 或 https:// 下载链接"
            size="large"
            :disabled="store.dispatchLoading"
            clearable
          />
          <div class="block-hint">学生端直接从该地址下载，不经过服务端中转</div>
        </div>

        <div v-else class="local-pick-wrap">
          <div v-if="store.dispatchLocalFiles.length === 0" class="local-empty" @click="showLocalBrowse = true">
            <el-icon :size="40"><FolderOpened /></el-icon>
            <div class="local-empty-tip">点击从服务器本机选择文件（可多选）</div>
            <div class="local-empty-hint">服务端不会复制副本，直接以原路径发布给学生端</div>
          </div>
          <div v-else class="local-file-list">
            <div
              v-for="(f, idx) in store.dispatchLocalFiles"
              :key="f.path"
              class="local-file-row"
              :class="{ active: store.uploadStats?.fileIndex === idx && store.dispatchLoading }"
            >
              <el-icon :size="20" class="file-icon"><Document /></el-icon>
              <div class="file-info">
                <div class="filename" :title="f.path">{{ f.name }}</div>
                <div class="filepath">{{ f.path }}</div>
              </div>
              <div class="filesize">{{ prettyBytes(f.size) }}</div>
              <el-icon
                v-if="store.uploadStats?.fileIndex === idx && store.dispatchLoading"
                class="processing-icon is-loading"
              ><Loading /></el-icon>
              <el-button
                v-else-if="!store.dispatchLoading"
                text type="danger"
                @click="removeLocalAt(idx)"
              >
                <el-icon><Close /></el-icon>
              </el-button>
            </div>
            <div class="local-footer">
              <el-button
                v-if="!store.dispatchLoading"
                size="small" text
                @click="showLocalBrowse = true"
              >
                <el-icon><Plus /></el-icon>
                添加更多
              </el-button>
              <span class="local-summary">
                共 {{ store.dispatchLocalFiles.length }} 个 · {{ prettyBytes(localTotalBytes) }}
              </span>
            </div>
          </div>
          <div v-if="isMultipleLocalFiles" class="block-hint warning">
            <el-icon><InfoFilled /></el-icon>
            多文件下发时不支持"解压"和"指定保存文件名"，其它设置对所有文件生效
          </div>
        </div>
      </section>

      <!-- 下发设置 -->
      <section class="form-block">
        <div class="block-header">
          <el-icon class="block-icon"><Setting /></el-icon>
          <span class="block-label">下发设置</span>
        </div>

        <div class="settings-grid">
          <!-- 保存到 -->
          <div class="settings-item">
            <div class="item-label">保存到</div>
            <div class="input-row">
              <el-select
                v-model="store.dispatchSaveDir"
                placeholder="桌面（默认）"
                :disabled="store.dispatchLoading || !!store.dispatchCustomSaveDir"
                clearable
                style="flex: 1"
                @change="store.dispatchCustomSaveDir = ''"
              >
                <el-option
                  v-for="item in saveDirOptions"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
              <el-button
                :disabled="store.dispatchLoading"
                @click="showSaveDirBrowse = true"
              >
                <el-icon><FolderOpened /></el-icon>
                浏览
              </el-button>
            </div>
            <div v-if="store.dispatchCustomSaveDir" class="custom-dir-tag">
              <el-tag closable type="info" @close="clearCustomSaveDir">
                {{ store.dispatchCustomSaveDir }}
              </el-tag>
            </div>
          </div>

          <!-- 完成后 -->
          <div class="settings-item">
            <div class="item-label">完成后</div>
            <el-radio-group
              v-model="store.dispatchPostAction"
              :disabled="store.dispatchLoading"
              class="post-action-group"
            >
              <el-radio-button value="none">不操作</el-radio-button>
              <el-radio-button value="run">运行 / 打开</el-radio-button>
              <el-radio-button value="extract" :disabled="!isArchiveFile || isMultipleFiles">
                解压
              </el-radio-button>
              <el-radio-button value="open_dir">打开目录</el-radio-button>
              <el-radio-button value="run_admin">管理员运行</el-radio-button>
            </el-radio-group>
            <div v-if="store.dispatchPostAction === 'run'" class="item-hint">
              程序直接运行；图片、表格等文件使用学生电脑的默认软件打开，未关联软件时提示选择打开方式。
            </div>
            <div
              v-if="!isArchiveFile && !isMultipleFiles && store.dispatchPostAction !== 'extract'"
              class="item-hint"
            >
              仅压缩包（.zip / .rar / .7z / .tar.*）可选"解压"
            </div>

            <!-- 解压目录选择（仅 extract 时显示） -->
            <div v-if="store.dispatchPostAction === 'extract'" class="extract-dir-section">
              <div class="sub-label">解压到：</div>
              <div class="input-row">
                <el-input
                  v-model="store.dispatchExtractDir"
                  placeholder="留空则解压到文件所在目录"
                  :disabled="store.dispatchLoading || !!store.dispatchCustomExtractDir"
                  clearable
                  style="flex: 1"
                  @input="store.dispatchCustomExtractDir = ''"
                />
                <el-button
                  :disabled="store.dispatchLoading"
                  @click="showExtractDirBrowse = true"
                >
                  <el-icon><FolderOpened /></el-icon>
                  浏览
                </el-button>
              </div>
              <div v-if="store.dispatchCustomExtractDir" class="custom-dir-tag">
                <el-tag closable type="info" @close="clearCustomExtractDir">
                  {{ store.dispatchCustomExtractDir }}
                </el-tag>
              </div>
            </div>

            <!-- 运行参数（仅 运行 / 管理员运行 时显示，用于批量静默安装） -->
            <div
              v-if="store.dispatchPostAction === 'run' || store.dispatchPostAction === 'run_admin'"
              class="run-args-section"
            >
              <div class="sub-label">运行参数（可选）：</div>
              <el-input
                v-model="store.dispatchRunArgs"
                placeholder="如 /S 或 /VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
                :disabled="store.dispatchLoading"
                clearable
              />
              <div class="run-args-presets">
                <span class="preset-label">静默安装常用：</span>
                <el-button
                  v-for="p in runArgPresets"
                  :key="p.label"
                  size="small"
                  :disabled="store.dispatchLoading"
                  @click="store.dispatchRunArgs = p.value"
                >{{ p.label }}</el-button>
              </div>
              <div class="item-hint">
                参数以命令行形式传给程序，适合批量静默装软件。不同安装包开关不同：
                NSIS 用 <code>/S</code>、Inno Setup 用 <code>/VERYSILENT</code>、
                InstallShield 用 <code>/s</code>；<code>.msi</code> 会自动经 msiexec 安装（可填 <code>/qn /norestart</code>）。
                需要写盘到 Program Files 时请选「管理员运行」。
              </div>
            </div>
          </div>
        </div>

        <!-- 高级选项 -->
        <div class="advanced-block">
          <button type="button" class="advanced-toggle" @click="advancedOpen = !advancedOpen">
            <el-icon :class="{ rotated: advancedOpen }"><ArrowRight /></el-icon>
            <span>高级选项</span>
            <span v-if="advancedSummary" class="advanced-summary">· {{ advancedSummary }}</span>
          </button>
          <div v-show="advancedOpen" class="advanced-content">
            <div class="settings-item">
              <div class="item-label">保存为文件名（可选）</div>
              <el-input
                v-model="store.dispatchSaveAs"
                :placeholder="isMultipleFiles ? '多文件下发不可用，将使用各文件原始名称' : '留空则使用原文件名'"
                :disabled="store.dispatchLoading || isMultipleFiles"
                clearable
              />
            </div>
            <div class="settings-item">
              <el-checkbox
                v-model="store.dispatchOverwrite"
                :disabled="store.dispatchLoading"
              >
                如果文件已存在则覆盖
              </el-checkbox>
            </div>
          </div>
        </div>
      </section>

      <!-- 多任务下发结果（下发后出现，与表单同卡，归入"产出区"）-->
      <section v-if="visibleTasks.length > 0" class="result-section">
        <div class="section-hd">
          <span class="section-title">下发结果</span>
          <div class="result-tabs" v-if="visibleTasks.length > 1">
            <UiButton
              v-for="(t, idx) in visibleTasks"
              :key="t.file_id"
              size="sm"
              :variant="t.file_id === activeTaskId ? 'primary' : 'default'"
              @click="activeTaskId = t.file_id"
            >
              <span class="result-tab-name">{{ idx + 1 }}. {{ t.filename }}</span>
            </UiButton>
          </div>
        </div>

        <TransferResultCard
          v-if="activeTask"
          :title="dispatchCardTitle"
          :subtitle="activeTask.filename"
          :status="dispatchCardStatus"
          :total="activeSummary.total"
          :ok-count="activeSummary.okCount"
          :fail-count="activeSummary.failCount"
          :result-rows="activeResultRows"
        />
        <div
          v-if="activeSummary.downloadingCount > 0"
          class="downloading-hint"
        >
          <el-icon class="is-loading"><Loading /></el-icon>
          {{ activeSummary.downloadingCount }} 台设备正在下载中...
          <el-button text type="primary" size="small" @click="store.progressDrawerVisible = true" style="margin-left: 8px">
            查看进度
          </el-button>
        </div>
      </section>

      <!-- 下发后操作执行状态（与表单同卡，归入"产出区"）-->
      <section v-if="activeTask && hasPostAction" class="post-action-section">
        <div class="section-hd">
          <span class="section-title">{{ postActionLabel }}执行状态</span>
          <el-tag v-if="postActionAllDone" type="success" size="small">全部完成</el-tag>
          <el-tag v-else-if="store.postActionSummary.failCount > 0" type="danger" size="small">
            {{ store.postActionSummary.failCount }} 个失败
          </el-tag>
          <el-tag v-else type="info" size="small">
            等待中 {{ store.postActionSummary.total }} / {{ activeSummary.okCount }}
          </el-tag>
        </div>

        <div class="post-action-summary">
          <span>
            已收到 {{ store.postActionSummary.total }} /
            {{ activeSummary.okCount }} 台设备反馈
          </span>
          <span v-if="store.postActionSummary.okCount > 0" class="pa-ok">
            成功 {{ store.postActionSummary.okCount }}
          </span>
          <span v-if="store.postActionSummary.failCount > 0" class="pa-fail">
            失败 {{ store.postActionSummary.failCount }}
          </span>
        </div>

        <el-table
          :data="postActionResultRows"
          stripe
          size="small"
          max-height="320"
          style="width: 100%; margin-top: 12px"
        >
          <el-table-column label="设备" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ deviceLabel(row.device_id) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="80" align="center">
            <template #default="{ row }">
              <el-tag v-if="row.ok" type="success" size="small">成功</el-tag>
              <el-tag v-else-if="row.received" type="danger" size="small">失败</el-tag>
              <el-tag v-else type="info" size="small">等待</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="详情" min-width="200">
            <template #default="{ row }">
              <span v-if="row.error" class="pa-error-text">{{ row.error }}</span>
              <span v-else-if="row.detail" class="pa-detail-text">{{ row.detail }}</span>
              <span v-else class="pa-waiting-text">等待执行结果...</span>
            </template>
          </el-table-column>
        </el-table>
      </section>

      <!-- 使用说明（仅首次进入时展示，与表单同卡）-->
      <section v-if="!store.currentDispatchTask" class="tips-section">
        <div class="tips-header">
          <el-icon><InfoFilled /></el-icon>
          <span>小贴士</span>
        </div>
        <ul class="tips-list">
          <li>支持一次选择多个文件进行批量下发</li>
          <li>"直链下发"由学生端直接从外部 URL 下载，适合大文件或已有下载地址的场景</li>
          <li>单个压缩包可在"完成后"选择解压；其它可选项包括运行或打开文件 / 打开目录 / 管理员运行</li>
        </ul>
      </section>
    </UiCard>

    <!-- 保存位置浏览对话框 -->
    <RemoteBrowseDialog
      v-model="showSaveDirBrowse"
      dialog-title="选择保存位置"
      :dir-only="true"
      @confirm="handleSaveDirConfirm"
    />

    <!-- 解压目录浏览对话框 -->
    <RemoteBrowseDialog
      v-model="showExtractDirBrowse"
      dialog-title="选择解压目标目录"
      :dir-only="true"
      @confirm="handleExtractDirConfirm"
    />

    <!-- 本机文件选择对话框 (仅 localhost 访问可用) -->
    <LocalBrowseDialog
      v-if="isLocalAccess"
      v-model="showLocalBrowse"
      @confirm="handleLocalFilesConfirm"
    />

    <!-- 文件库对话框（复用历史上传过的文件，无需重传） -->
    <el-dialog
      v-model="libraryDialogVisible"
      title="从文件库选择（复用历史文件，无需重传）"
      width="min(960px, 94vw)"
      top="8vh"
      append-to-body
      @open="onLibraryDialogOpen"
    >
      <div class="library-toolbar">
        <el-input
          v-model="store.libraryQuery"
          class="library-search-input"
          placeholder="按文件名搜索"
          clearable
          size="default"
          style="width: 220px"
          @keyup.enter="reloadLibrary"
          @clear="reloadLibrary"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-button :icon="Refresh" @click="reloadLibrary" :loading="store.libraryLoading">
          刷新
        </el-button>
        <el-button
          type="danger" plain
          class="library-delete-btn"
          :disabled="librarySelection.length === 0"
          @click="handleBatchDelete"
        >
          <el-icon><Delete /></el-icon> 删除选中{{ librarySelection.length ? ` (${librarySelection.length})` : '' }}
        </el-button>
      </div>

      <div v-if="isMobile" v-loading="store.libraryLoading" class="library-mobile-list">
        <div v-if="store.libraryItems.length > 0" class="library-mobile-select-bar">
          <el-checkbox
            :model-value="allLibraryPageSelected"
            :indeterminate="libraryPageSelectedCount > 0 && !allLibraryPageSelected"
            @change="toggleAllLibraryPage"
          >
            全选本页 ({{ store.libraryItems.length }})
          </el-checkbox>
        </div>
        <MobileListCard
          v-for="row in store.libraryItems"
          :key="row.file_id"
          class="stack-actions-card"
          :selectable="true"
          :selected="isLibrarySelected(row)"
          @update:selected="(val: boolean) => toggleLibraryRow(row, val)"
        >
          <template #title>
            <el-icon style="vertical-align: -2px; margin-right: 4px"><Document /></el-icon>
            {{ row.filename }}
          </template>
          <template #status>
            <el-tag v-if="isPicked(row.file_id)" size="small" type="success" effect="plain">已填充</el-tag>
            <el-tag v-else-if="row.is_external" size="small" type="info" effect="plain">本机</el-tag>
          </template>
          <template #meta>
            <span>{{ prettyBytes(row.size) }}</span>
            <span>下发 {{ row.use_count }} 次</span>
            <span>上传: {{ fmtTime(row.created_at) || '—' }}</span>
            <span v-if="row.last_used_at">最近: {{ fmtTime(row.last_used_at) }}</span>
            <span v-if="auth.isAdmin && row.created_by">创建者: {{ row.created_by }}</span>
          </template>
          <template #actions>
            <el-button
              type="primary" plain size="small"
              :disabled="store.dispatchLoading || isPicked(row.file_id)"
              @click="handleFill(row)"
            >填充</el-button>
            <el-button type="danger" plain size="small" @click="handleSingleDelete(row)">删除</el-button>
          </template>
        </MobileListCard>
        <div v-if="!store.libraryLoading && store.libraryItems.length === 0" class="library-empty">
          暂无文件。上传或本机登记的下发文件会自动出现在这里。
        </div>
      </div>

      <el-table
        v-else
        ref="libTableRef"
        :data="store.libraryItems"
        row-key="file_id"
        size="small"
        height="360"
        :default-sort="initialLibrarySort"
        v-loading="store.libraryLoading"
        @selection-change="(rows: LibraryFileItem[]) => (librarySelection = rows)"
        @row-contextmenu="onLibraryRowContextMenu"
        @sort-change="onLibrarySortChange"
      >
        <el-table-column type="selection" width="40" reserve-selection />
        <el-table-column
          prop="filename"
          label="文件名"
          min-width="180"
          sortable="custom"
          :sort-orders="TEXT_SORT_ORDERS"
          show-overflow-tooltip
        >
          <template #default="{ row }">
            <el-icon style="vertical-align: -2px; margin-right: 4px"><Document /></el-icon>
            {{ row.filename }}
            <el-tag v-if="row.is_external" size="small" type="info" effect="plain" style="margin-left: 4px">本机</el-tag>
            <el-tag v-if="isPicked(row.file_id)" size="small" type="success" effect="plain" style="margin-left: 4px">已填充</el-tag>
          </template>
        </el-table-column>
        <el-table-column
          prop="size"
          label="大小"
          width="96"
          sortable="custom"
          :sort-orders="METRIC_SORT_ORDERS"
        >
          <template #default="{ row }">{{ prettyBytes(row.size) }}</template>
        </el-table-column>
        <el-table-column
          prop="use_count"
          label="下发次数"
          width="105"
          align="center"
          sortable="custom"
          :sort-orders="METRIC_SORT_ORDERS"
        >
          <template #default="{ row }">{{ row.use_count }}</template>
        </el-table-column>
        <el-table-column
          prop="created_at"
          label="上传时间"
          width="148"
          sortable="custom"
          :sort-orders="DEFAULT_TIME_SORT_ORDERS"
        >
          <template #default="{ row }">{{ fmtTime(row.created_at) || '—' }}</template>
        </el-table-column>
        <el-table-column
          prop="last_used_at"
          label="最近使用"
          width="148"
          sortable="custom"
          :sort-orders="METRIC_SORT_ORDERS"
        >
          <template #default="{ row }">{{ fmtTime(row.last_used_at) || '—' }}</template>
        </el-table-column>
        <el-table-column
          v-if="auth.isAdmin"
          prop="created_by"
          label="创建者"
          width="104"
          sortable="custom"
          :sort-orders="TEXT_SORT_ORDERS"
          show-overflow-tooltip
        />
        <el-table-column label="操作" width="112" fixed="right">
          <template #default="{ row }">
            <el-button
              text type="primary" size="small"
              :disabled="store.dispatchLoading || isPicked(row.file_id)"
              @click="handleFill(row)"
            >填充</el-button>
            <el-button text type="danger" size="small" @click="handleSingleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <div class="library-empty">暂无文件。上传或本机登记的下发文件会自动出现在这里。</div>
        </template>
      </el-table>

      <div class="library-dialog-footer">
        <el-pagination
          :layout="isMobile ? 'prev, pager, next, total' : 'sizes, prev, pager, next, total'"
          :total="store.libraryTotal"
          :page-size="store.libraryPageSize"
          :page-sizes="[10, 20, 50, 100]"
          :current-page="store.libraryPage"
          @current-change="onLibraryPageChange"
          @size-change="onLibraryPageSizeChange"
        />
        <div class="library-dialog-picks" v-if="store.dispatchLibraryPicks.length > 0">
          已填充 {{ store.dispatchLibraryPicks.length }} 个
        </div>
      </div>

      <template #footer>
        <el-button @click="libraryDialogVisible = false">关闭</el-button>
        <el-button type="primary" @click="handleLibraryDialogDone">
          {{ batchFillableCount > 0 ? `填充并完成 (${batchFillableCount})` : '完成' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 文件库右键菜单 -->
    <ContextMenu
      v-model="libCtx.visible"
      :x="libCtx.x"
      :y="libCtx.y"
      :items="libraryMenuItems"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch, onActivated, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { TableInstance } from 'element-plus'
import {
  Upload, Document, FolderOpened, Setting,
  Loading, InfoFilled, ArrowRight, Close, Plus,
  Files, Delete, Refresh, Search
} from '@element-plus/icons-vue'
import { useFileTransferStore, type DispatchTask } from '@/stores/fileTransfer'
import { useDevicesStore } from '@/stores/devices'
import { useDeviceLabel } from '@/composables/useDeviceLabel'
import { useAuthStore } from '@/stores/auth'
import { extractApiErrorMessage } from '@/api/error'
import { createLatestRequest } from '@/utils/latestRequest'
import {
  getUploadLimits,
  type LibraryFileItem,
  type LibrarySortBy,
  type LibrarySortOrder,
} from '@/api/files'
import FileUploader from '@/components/files/FileUploader.vue'
import TransferResultCard from '@/components/files/TransferResultCard.vue'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import RemoteBrowseDialog from '@/components/files/RemoteBrowseDialog.vue'
import type { BrowseSelection } from '@/components/files/RemoteBrowseDialog.vue'
import LocalBrowseDialog from '@/components/files/LocalBrowseDialog.vue'
import type { LocalBrowseSelection } from '@/components/files/LocalBrowseDialog.vue'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiSegmented from '@/components/ui/UiSegmented.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useIsMobile } from '@/utils/responsive'

const isMobile = useIsMobile(900)

const store = useFileTransferStore()
const devicesStore = useDevicesStore()
const { labelFor: deviceLabel } = useDeviceLabel()
const auth = useAuthStore()

const showSaveDirBrowse = ref(false)
const showExtractDirBrowse = ref(false)
const showLocalBrowse = ref(false)
const advancedOpen = ref(false)
const activeTaskId = ref<string>('')

// 服务端在本机 / 局域网部署时已放开大小上限,前端文件选择器同步放开。
// 判定: 通过 localhost / 回环地址 / 私网 IPv4 访问 → 视为本地局域网部署。
const isLocalAccess = (() => {
  const h = window.location.hostname.toLowerCase()
  if (h === 'localhost' || h === '::1') return true
  if (/^127\./.test(h)) return true
  // 私网 IPv4: 10.x / 192.168.x / 172.16-31.x
  if (/^10\./.test(h) || /^192\.168\./.test(h)) return true
  if (/^172\.(1[6-9]|2\d|3[0-1])\./.test(h)) return true
  return false
})()
// 初值用上面的启发式兜底(老服务端没有 upload-limits 端点时仍可用);
// 拉到服务端返回的生效值后以其为准 —— 跟随系统设置「下发文件单文件上限」(0 = 不限制),
// 且服务端对本机/局域网访问的放开判定与 /upload 实际拦截口径一致。
const uploadMaxSize = ref(isLocalAccess ? 0 : 1024 * 1024 * 1024)
const uploadLimitsGuard = createLatestRequest()
async function refreshUploadMaxSize() {
  const token = uploadLimitsGuard.next()
  try {
    const v = Number((await getUploadLimits()).outgoing_max_bytes)
    if (!uploadLimitsGuard.isCurrent(token)) return
    if (Number.isFinite(v) && v >= 0) uploadMaxSize.value = v
  } catch {
    // 老服务端无此端点 / 网络异常 → 保留启发式初值
  }
}
refreshUploadMaxSize()
onActivated(refreshUploadMaxSize)

const saveDirOptions = [
  { label: '桌面', value: 'desktop' },
  { label: '文档', value: 'documents' },
  { label: '下载', value: 'downloads_system' },
]

// 模式选项 (UiSegmented 不支持 disabled 单项，local 模式仅在 isLocalAccess 时显示)
const modeOptions = computed(() => {
  const opts = [
    { label: '上传文件', value: 'upload' },
    { label: '直链下发', value: 'url' },
  ]
  if (isLocalAccess) {
    opts.push({ label: '本机文件', value: 'local' })
  }
  return opts
})

const ARCHIVE_EXTENSIONS = ['.zip', '.rar', '.7z', '.tar', '.tar.gz', '.tgz', '.tar.bz2', '.tar.xz']

// 上传模式下的待下发总数 = 新选文件 + 从文件库填充的历史文件
const uploadItemCount = computed(() => store.dispatchFiles.length + store.dispatchLibraryPicks.length)

const isMultipleFiles = computed(() => {
  if (store.dispatchMode === 'upload') return uploadItemCount.value > 1
  if (store.dispatchMode === 'local') return store.dispatchLocalFiles.length > 1
  return false
})
const isMultipleLocalFiles = computed(() =>
  store.dispatchMode === 'local' && store.dispatchLocalFiles.length > 1
)
const localTotalBytes = computed(() =>
  store.dispatchLocalFiles.reduce((acc, f) => acc + (Number(f.size) || 0), 0)
)

const isArchiveFile = computed(() => {
  let name = ''
  if (store.dispatchMode === 'upload') {
    if (uploadItemCount.value !== 1) return false
    const single = store.dispatchFiles[0]?.name || store.dispatchLibraryPicks[0]?.filename || ''
    name = (store.dispatchSaveAs || single).toLowerCase()
  } else if (store.dispatchMode === 'local') {
    const files = store.dispatchLocalFiles
    if (files.length !== 1) return false
    name = (store.dispatchSaveAs || files[0].name || '').toLowerCase()
  } else {
    const url = store.dispatchDirectUrl || ''
    const urlFilename = url.split('/').pop()?.split('?')[0] || ''
    name = (store.dispatchSaveAs || urlFilename || '').toLowerCase()
  }
  return ARCHIVE_EXTENSIONS.some(ext => name.endsWith(ext))
})

function prettyBytes(n: number): string {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  if (v < 1024 * 1024 * 1024) return `${(v / 1024 / 1024).toFixed(1)} MB`
  return `${(v / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function removeLocalAt(idx: number) {
  const next = store.dispatchLocalFiles.slice()
  next.splice(idx, 1)
  store.dispatchLocalFiles = next
}

function handleLocalFilesConfirm(sel: LocalBrowseSelection) {
  const seen = new Set(store.dispatchLocalFiles.map(f => f.path))
  const merged = store.dispatchLocalFiles.slice()
  for (const f of sel.files) {
    if (!seen.has(f.path)) {
      merged.push(f)
      seen.add(f.path)
    }
  }
  store.dispatchLocalFiles = merged
}

const selectedCount = computed(() => devicesStore.selectedIds.length)

const canDispatch = computed(() => {
  if (store.dispatchLoading || selectedCount.value === 0) return false
  if (store.dispatchMode === 'upload') return uploadItemCount.value > 0
  if (store.dispatchMode === 'local') return store.dispatchLocalFiles.length > 0
  return !!store.dispatchDirectUrl.trim()
})

// 按钮文案随上下文变化
const dispatchButtonLabel = computed(() => {
  if (store.dispatchLoading) return '下发中...'
  if (selectedCount.value === 0) return '请先选择目标设备'
  if (store.dispatchMode === 'upload') {
    const n = uploadItemCount.value
    if (n === 0) return '请先选择或从文件库填充文件'
    return n === 1
      ? `下发到 ${selectedCount.value} 台设备`
      : `下发 ${n} 个文件到 ${selectedCount.value} 台设备`
  }
  if (store.dispatchMode === 'local') {
    const n = store.dispatchLocalFiles.length
    if (n === 0) return '请先选择本机文件'
    return n === 1
      ? `下发到 ${selectedCount.value} 台设备`
      : `下发 ${n} 个文件到 ${selectedCount.value} 台设备`
  }
  if (!store.dispatchDirectUrl.trim()) return '请输入下载链接'
  return `直链下发到 ${selectedCount.value} 台设备`
})

// 多文件或非压缩包时, 若仍残留 extract 选择, 自动回退为 none
watch([isMultipleFiles, isArchiveFile], ([multi, archive]) => {
  if (store.dispatchPostAction === 'extract' && (multi || !archive)) {
    store.dispatchPostAction = 'none'
  }
})

// 高级选项摘要（帮助用户了解折叠区内的设置情况）
const advancedSummary = computed(() => {
  const parts: string[] = []
  if (store.dispatchSaveAs.trim()) parts.push('已设置文件名')
  if (store.dispatchOverwrite) parts.push('覆盖已存在')
  return parts.join(' · ')
})

// ===== 结果区：支持多任务切换 =====
const visibleTasks = computed<DispatchTask[]>(() => {
  return store.dispatchTaskList
    .slice()
    .sort((a, b) => (a.created_at < b.created_at ? -1 : 1))
})

watch(visibleTasks, (tasks) => {
  // 新任务创建 → 默认聚焦到最新一个
  if (tasks.length === 0) {
    activeTaskId.value = ''
    return
  }
  const exists = tasks.some(t => t.file_id === activeTaskId.value)
  if (!exists) {
    const latest = tasks[tasks.length - 1]
    activeTaskId.value = latest.file_id
  }
}, { immediate: true, deep: true })

const activeTask = computed<DispatchTask | null>(() => {
  if (!activeTaskId.value) return store.currentDispatchTask
  return visibleTasks.value.find(t => t.file_id === activeTaskId.value) || store.currentDispatchTask
})

const activeSummary = computed(() => store.computeDispatchSummary(activeTask.value))
const activeResultRows = computed(() => store.computeDispatchResultRows(activeTask.value))

const dispatchCardTitle = computed(() => {
  if (activeTask.value?.status === 'failed') return '下发失败'
  const s = activeSummary.value
  if (s.downloadingCount > 0 || s.queuedCount > 0) return '下发中'
  if (s.pausedCount > 0) return '下发已暂停'
  if (s.failCount > 0 && s.okCount > 0) return '部分下发成功'
  if (s.failCount > 0) return '下发失败'
  return '下发完成'
})

const dispatchCardStatus = computed<'loading' | 'done' | 'failed'>(() => {
  if (activeTask.value?.status === 'failed') return 'failed'
  const s = activeSummary.value
  if (s.downloadingCount > 0 || s.queuedCount > 0 || s.pausedCount > 0) return 'loading'
  if (s.failCount > 0 && s.okCount === 0) return 'failed'
  return 'done'
})

const hasPostAction = computed(() => {
  return store.dispatchPostAction && store.dispatchPostAction !== 'none'
})

const postActionLabel = computed(() => {
  const labels: Record<string, string> = {
    run: '运行 / 打开文件',
    run_admin: '管理员运行',
    open_dir: '打开目录',
    extract: '解压文件',
  }
  return labels[store.dispatchPostAction] || '后续操作'
})

// 静默安装常用参数快填（点击直接填入运行参数输入框）
const runArgPresets = [
  { label: 'NSIS /S', value: '/S' },
  { label: 'Inno 静默', value: '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' },
  { label: 'InstallShield /s', value: '/s' },
  { label: 'MSI /qn', value: '/qn /norestart' },
]

const postActionAllDone = computed(() => {
  const okDevices = activeSummary.value.okCount
  return okDevices > 0 && store.postActionSummary.total >= okDevices
    && store.postActionSummary.failCount === 0
})

const postActionResultRows = computed(() => {
  const task = activeTask.value
  if (!task) return []
  return task.target_device_ids
    .filter(id => task.results[id]?.ok)
    .map(id => {
      const r = store.getDevicePostActionResult(id)
      return {
        device_id: id,
        received: !!r,
        ok: r?.ok ?? false,
        error: r?.error || '',
        detail: r?.detail || '',
      }
    })
})

function clearCustomSaveDir() {
  store.dispatchCustomSaveDir = ''
}

function clearCustomExtractDir() {
  store.dispatchCustomExtractDir = ''
}

function handleSaveDirConfirm(selection: BrowseSelection) {
  const dir = selection.currentDir || (selection.paths.length > 0 ? selection.paths[0] : '')
  if (dir) {
    store.dispatchCustomSaveDir = dir
    store.dispatchSaveDir = ''
  }
}

function handleExtractDirConfirm(selection: BrowseSelection) {
  const dir = selection.currentDir || (selection.paths.length > 0 ? selection.paths[0] : '')
  if (dir) {
    store.dispatchCustomExtractDir = dir
    store.dispatchExtractDir = ''
  }
}

async function handleDispatch() {
  if (!canDispatch.value) return

  if (store.dispatchPostAction === 'extract' && !isArchiveFile.value) {
    ElMessage.warning('当前文件不是压缩包格式，无法解压')
    return
  }

  try {
    if (store.dispatchMode === 'upload') {
      await store.uploadAndDispatch(devicesStore.selectedIds)
    } else if (store.dispatchMode === 'local') {
      await store.dispatchByLocalPath(devicesStore.selectedIds)
    } else {
      await store.dispatchByUrl(devicesStore.selectedIds)
    }
    // 下发是「加入队列发送」(异步)，此刻设备还在排队/下载中，结果经 WS 事件陆续回来，
    // 所以这里不报「成功 X 台」，只说明任务已提交、并提示真正提交失败(被立即拒绝)的设备。
    const s = activeSummary.value
    const accepted = s.total - s.failCount
    if (s.failCount === 0) {
      ElMessage.success(`下发任务已提交，正在发送到 ${s.total} 台设备`)
    } else if (accepted > 0) {
      ElMessage.warning(`下发任务已提交到 ${accepted} 台设备，${s.failCount} 台提交失败`)
    } else {
      ElMessage.error(`下发失败：${s.failCount} 台设备均未能提交`)
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '下发失败'))
  }
}

// ===== 文件库 =====
type ElSortOrder = 'ascending' | 'descending'
const TEXT_SORT_ORDERS: (ElSortOrder | null)[] = ['ascending', 'descending', null]
const METRIC_SORT_ORDERS: (ElSortOrder | null)[] = ['descending', 'ascending', null]
const DEFAULT_TIME_SORT_ORDERS: (ElSortOrder | null)[] = ['descending', 'ascending']
const VALID_LIBRARY_SORT_PROPS = new Set<LibrarySortBy>([
  'created_at',
  'filename',
  'size',
  'use_count',
  'last_used_at',
  'created_by',
])

const librarySelection = ref<LibraryFileItem[]>([])
const libTableRef = ref<TableInstance>()
const libCtx = reactive({ visible: false, x: 0, y: 0, row: null as LibraryFileItem | null })
const libraryDialogVisible = ref(false)
let syncingLibrarySort = false

function toElSortOrder(dir: LibrarySortOrder): ElSortOrder {
  return dir === 'asc' ? 'ascending' : 'descending'
}

if (!auth.isAdmin && store.librarySortBy === 'created_by') {
  store.librarySortBy = 'created_at'
  store.librarySortOrder = 'desc'
}

const initialLibrarySort: { prop: LibrarySortBy; order: ElSortOrder } = {
  prop: store.librarySortBy,
  order: toElSortOrder(store.librarySortOrder),
}

function syncLibraryTableSortIndicator() {
  if (!libTableRef.value) return
  syncingLibrarySort = true
  try {
    libTableRef.value.sort(store.librarySortBy, toElSortOrder(store.librarySortOrder))
  } finally {
    syncingLibrarySort = false
  }
}

// 文件库填充的历史文件直接并入上传区列表显示
const uploaderPicked = computed(() =>
  store.dispatchLibraryPicks.map(p => ({ id: p.file_id, name: p.filename, size: p.size }))
)

function fmtTime(s: string): string {
  if (!s) return ''
  return s.replace('T', ' ').slice(0, 16)
}

function isPicked(fileId: string): boolean {
  return store.dispatchLibraryPicks.some(p => p.file_id === fileId)
}

function openLibraryDialog() {
  libraryDialogVisible.value = true
}

// 「完成」= 把勾选中尚未填充的文件填充到待下发清单，然后关闭对话框
function handleLibraryDialogDone() {
  if (batchFillableCount.value > 0 && !store.dispatchLoading) {
    handleBatchFill()
    libTableRef.value?.clearSelection()
  }
  libraryDialogVisible.value = false
}

// 每次打开对话框时刷新文件库，确保新上传文件、最新使用次数和排序状态一致
function onLibraryDialogOpen() {
  if (!auth.isAdmin && store.librarySortBy === 'created_by') {
    store.librarySortBy = 'created_at'
    store.librarySortOrder = 'desc'
  }
  nextTick(syncLibraryTableSortIndicator)
  store.loadLibrary().catch((e) => ElMessage.error(extractApiErrorMessage(e, '加载文件库失败')))
}

async function onLibrarySortChange({
  prop,
  order,
}: {
  prop?: string | null
  order?: ElSortOrder | null
}) {
  if (syncingLibrarySort) return
  const candidate = (prop || '') as LibrarySortBy
  const hasOrder = order === 'ascending' || order === 'descending'
  const nextProp: LibrarySortBy =
    hasOrder && VALID_LIBRARY_SORT_PROPS.has(candidate) ? candidate : 'created_at'
  const nextOrder: LibrarySortOrder =
    hasOrder && VALID_LIBRARY_SORT_PROPS.has(candidate)
      ? (order === 'ascending' ? 'asc' : 'desc')
      : 'desc'

  const changed =
    store.librarySortBy !== nextProp || store.librarySortOrder !== nextOrder
  store.librarySortBy = nextProp
  store.librarySortOrder = nextOrder

  // 取消列排序（第 3 次点击）时回落到默认“上传时间最新”并同步表头箭头
  if (!hasOrder) {
    syncLibraryTableSortIndicator()
  }
  if (!changed) return

  store.libraryPage = 1
  try {
    await store.loadLibrary()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '加载文件库失败'))
  }
}

function handleFill(row: LibraryFileItem) {
  const added = store.addLibraryPick(row)
  ElMessage[added ? 'success' : 'info'](added ? `已填充「${row.filename}」` : '该文件已在待下发清单中')
}

// 勾选行里尚未填充的数量（已填充的会被 addLibraryPick 跳过）
const batchFillableCount = computed(() =>
  librarySelection.value.filter(r => !isPicked(r.file_id)).length
)

function handleBatchFill() {
  const rows = librarySelection.value
  if (rows.length === 0) return
  let added = 0
  for (const row of rows) {
    if (store.addLibraryPick(row)) added += 1
  }
  if (added > 0) {
    ElMessage.success(`已批量填充 ${added} 个文件到待下发清单`)
  } else {
    ElMessage.info('选中的文件均已在待下发清单中')
  }
}

async function reloadLibrary() {
  store.libraryPage = 1
  try {
    await store.loadLibrary()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '加载文件库失败'))
  }
}

async function onLibraryPageChange(page: number) {
  store.libraryPage = page
  try {
    await store.loadLibrary()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '加载文件库失败'))
  }
}

async function onLibraryPageSizeChange(size: number) {
  store.libraryPageSize = size
  store.libraryPage = 1
  try {
    await store.loadLibrary()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '加载文件库失败'))
  }
}

async function doDeleteLibrary(fileIds: string[]) {
  if (fileIds.length === 0) return
  try {
    await ElMessageBox.confirm(
      `确定删除选中的 ${fileIds.length} 个文件吗？正在下发中的文件会被跳过；本机登记文件仅解除登记，不会删除源文件。`,
      '删除文件库文件',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const res = await store.deleteLibraryFiles(fileIds)
    // 已被删除的文件如果在待下发清单里，一并移除，避免下发到已删除文件
    res.deleted.forEach(id => store.removeLibraryPick(id))
    const skipped = res.skipped?.length || 0
    if (skipped > 0) {
      ElMessage.warning(`已删除 ${res.deleted.length} 个，跳过 ${skipped} 个（${res.skipped[0]?.reason || ''}）`)
    } else {
      ElMessage.success(`已删除 ${res.deleted.length} 个文件`)
    }
    // reserve-selection 会跨页保留勾选，被删掉的行必须显式清掉，避免残留在选中集里
    libTableRef.value?.clearSelection()
    librarySelection.value = []
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '删除失败'))
  }
}

function handleSingleDelete(row: LibraryFileItem) {
  doDeleteLibrary([row.file_id])
}

function handleBatchDelete() {
  doDeleteLibrary(librarySelection.value.map(r => r.file_id))
}

function isLibrarySelected(row: LibraryFileItem): boolean {
  return librarySelection.value.some(r => r.file_id === row.file_id)
}

function toggleLibraryRow(row: LibraryFileItem, checked: boolean) {
  if (checked) {
    if (!isLibrarySelected(row)) librarySelection.value = [...librarySelection.value, row]
  } else {
    librarySelection.value = librarySelection.value.filter(r => r.file_id !== row.file_id)
  }
}

const libraryPageSelectedCount = computed(() =>
  store.libraryItems.filter(r => isLibrarySelected(r)).length
)

const allLibraryPageSelected = computed(() =>
  store.libraryItems.length > 0 && libraryPageSelectedCount.value === store.libraryItems.length
)

function toggleAllLibraryPage(val: unknown) {
  const checked = Boolean(val)
  const pageIds = new Set(store.libraryItems.map(r => r.file_id))
  const others = librarySelection.value.filter(r => !pageIds.has(r.file_id))
  librarySelection.value = checked ? [...others, ...store.libraryItems] : others
}

function onLibraryRowContextMenu(row: LibraryFileItem, _col: unknown, e: MouseEvent) {
  e.preventDefault()
  libCtx.row = row
  libCtx.x = e.clientX
  libCtx.y = e.clientY
  libCtx.visible = true
}

const libraryMenuItems = computed<ContextMenuItem[]>(() => {
  const row = libCtx.row
  if (!row) return []
  const items: ContextMenuItem[] = [
    { label: '填充到待下发', icon: Upload, action: () => handleFill(row), disabled: isPicked(row.file_id) },
  ]
  if (batchFillableCount.value > 1) {
    items.push({
      label: `批量填充选中的 ${batchFillableCount.value} 个`,
      icon: Upload,
      action: handleBatchFill,
      disabled: store.dispatchLoading,
    })
  }
  items.push(
    { separator: true },
    { label: '删除', icon: Delete, action: () => handleSingleDelete(row), danger: true },
  )
  if (librarySelection.value.length > 1) {
    items.push({ label: `删除选中的 ${librarySelection.value.length} 个`, icon: Delete, action: handleBatchDelete, danger: true })
  }
  return items
})
</script>

<style scoped lang="scss">
.dispatch-page {
  min-height: 400px;
}

.dispatch-card {
  margin-bottom: 20px;
}

/* card-hd: title + actions row inside UiCard header slot */
.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.card-title-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.card-title {
  font-weight: 600;
  font-size: 16px;
}

.card-subtitle {
  font-size: 12px;
  color: var(--text-muted);
  font-weight: normal;
}

// ===== 模式切换 + 目标设备（同一行）=====
.mode-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 20px;
}

.target-picker {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.target-label {
  font-size: 13px;
  color: var(--text-secondary);
}

.target-warn {
  padding: 2px 8px;
  border-radius: 10px;
  font-size: 12px;
  font-weight: 500;
  background: rgba(230, 162, 60, 0.12);
  color: var(--warning, #e6a23c);
}

// 头部行动按钮（下发 / 重新选择，位于卡片右上角）
.card-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.dispatch-btn {
  min-height: 38px;
  font-weight: 500;
}

// "从文件库选择"按钮靠右
.block-header-actions {
  margin-left: auto;
}

// ===== 分组 =====
.form-block {
  padding-bottom: 20px;
  margin-bottom: 20px;
  border-bottom: 1px dashed var(--border-color);

  &:last-of-type {
    border-bottom: none;
    margin-bottom: 0;
  }
}

.block-header {
  flex-wrap: wrap;
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.block-icon {
  color: var(--accent);
  font-size: 16px;
}

.block-label {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.block-badge {
  padding: 2px 8px;
  border-radius: 10px;
  font-size: 12px;
  font-weight: 500;
  background: var(--bg-muted, rgba(0, 0, 0, 0.05));
  color: var(--text-secondary);

  &.ok {
    background: rgba(103, 194, 58, 0.12);
    color: var(--success, #67c23a);
  }

  &.warn {
    background: rgba(230, 162, 60, 0.12);
    color: var(--warning, #e6a23c);
  }
}

.block-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  gap: 6px;

  &.warning {
    padding: 6px 10px;
    color: var(--warning, #e6a23c);
    background: rgba(230, 162, 60, 0.08);
    border-radius: 6px;
  }
}

.url-input-wrap {
  display: flex;
  flex-direction: column;
  gap: 0;
}

// ===== 本机文件挑选 =====
.local-pick-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.local-empty {
  border: 2px dashed var(--border-color);
  border-radius: 12px;
  padding: 32px 24px;
  text-align: center;
  cursor: pointer;
  transition: all 0.2s ease;
  background: var(--bg-panel);
  min-height: 140px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--text-muted);

  &:hover {
    border-color: var(--accent);
    background: rgba(var(--accent-rgb), 0.04);
    color: var(--accent);
  }
}

.local-empty-tip {
  font-size: 15px;
  color: var(--text-primary);
}

.local-empty-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.local-file-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 8px;
  background: var(--bg-panel);
}

.local-file-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--bg-muted, rgba(0, 0, 0, 0.02));

  &.active {
    background: rgba(var(--accent-rgb), 0.08);
    outline: 1px solid var(--accent);
  }

  .file-icon { color: var(--accent); flex-shrink: 0; }

  .file-info {
    flex: 1;
    min-width: 0;
  }

  .filename {
    font-size: 14px;
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .filepath {
    font-size: 12px;
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .filesize {
    font-size: 12px;
    color: var(--text-secondary);
    flex-shrink: 0;
  }

  .processing-icon {
    color: var(--accent);
  }
}

.local-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 6px 0;
}

.local-summary {
  font-size: 12px;
  color: var(--text-muted);
}

// ===== 下发设置 =====
.settings-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.3fr);
  gap: 20px 32px;
}

.settings-item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;

  .item-label {
    font-size: 13px;
    color: var(--text-secondary);
  }

  .item-hint {
    font-size: 12px;
    color: var(--text-muted);
  }
}

.input-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.custom-dir-tag {
  overflow: hidden;

  .el-tag {
    max-width: 100%;
  }
}

.post-action-group {
  display: flex;
  flex-wrap: wrap;
  gap: 0;
}

.extract-dir-section,
.run-args-section {
  margin-top: 6px;
  padding: 10px 12px;
  background: var(--bg-muted, rgba(0, 0, 0, 0.03));
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;

  .sub-label {
    font-size: 12px;
    color: var(--text-secondary);
  }
}

.run-args-presets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;

  .preset-label {
    font-size: 12px;
    color: var(--text-secondary);
  }
}

.run-args-section {
  .item-hint code {
    padding: 0 4px;
    border-radius: 3px;
    background: var(--bg-muted, rgba(0, 0, 0, 0.06));
    font-family: Consolas, 'Courier New', monospace;
    font-size: 12px;
  }
}

// ===== 高级选项（可折叠）=====
.advanced-block {
  margin-top: 18px;
  border-top: 1px dashed var(--border-color);
  padding-top: 12px;
}

.advanced-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 0;
  background: transparent;
  border: none;
  cursor: pointer;
  color: var(--text-secondary);
  font-size: 13px;

  &:hover {
    color: var(--accent);
  }

  .el-icon {
    transition: transform 0.2s ease;
    &.rotated { transform: rotate(90deg); }
  }
}

.advanced-summary {
  font-size: 12px;
  color: var(--text-muted);
}

.advanced-content {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 12px 14px;
  background: var(--bg-muted, rgba(0, 0, 0, 0.02));
  border-radius: 6px;
}

// ===== 产出区（下发结果 / 下发后状态，与表单同卡）=====
// 用一条更明显的上分隔线 + 留白，把上方"填写区"和下方"产出"分界（对应设计里的 ═）。
// 结果卡(TransferResultCard)自带边框+底色，故产出区本身不再叠加底色卡壳，避免
// 双层卡片反而更厚重。
.result-section,
.post-action-section {
  margin-top: 20px;
  padding-top: 20px;
  border-top: 2px solid var(--border-color);
}

// 结果区与紧随其后的状态区同属产出区，二者之间用轻分隔即可，不重复粗线
.result-section + .post-action-section {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px dashed var(--border-color);
}

.section-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.section-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

// ===== 结果区 =====
.result-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 70%;
}

.result-tab-name {
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
  vertical-align: bottom;
}

.downloading-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 12px;
  padding: 8px 12px;
  background: rgba(var(--warning-rgb, 234, 179, 8), 0.08);
  border-radius: 6px;
  color: var(--warning);
  font-size: 13px;
}

// ===== 小贴士（首屏未下发时显示，与表单同卡）=====
.tips-section {
  margin-top: 18px;
  padding: 14px 18px;
  border: 1px dashed var(--border-color);
  border-radius: 10px;
}

.tips-header {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--text-secondary);
  font-weight: 500;
  margin-bottom: 8px;

  .el-icon {
    color: var(--accent);
  }
}

.tips-list {
  margin: 0;
  padding-left: 24px;
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.8;
}

// ===== 下发后操作结果区（保留原样式）=====
.post-action-summary {
  display: flex;
  gap: 16px;
  align-items: center;
  font-size: 13px;
  color: var(--text-secondary);
}

.pa-ok { color: var(--success, #67c23a); font-weight: 500; }
.pa-fail { color: var(--danger, #f56c6c); font-weight: 500; }
.pa-error-text { color: var(--danger, #f56c6c); font-size: 12px; }
.pa-detail-text { color: var(--success, #67c23a); font-size: 12px; }
.pa-waiting-text { color: var(--text-muted, #c0c4cc); font-size: 12px; }

@media (max-width: 900px) {
  .settings-grid {
    grid-template-columns: 1fr;
    gap: 16px;
  }

  .result-tabs {
    max-width: 100%;
  }

  .card-hd,
  .section-hd {
    flex-direction: column;
    align-items: flex-start;
  }
}

/* ===== 文件库 ===== */
.library-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

// 删除选中固定在工具条最右侧
.library-delete-btn {
  margin-left: auto;
}

.library-dialog-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 10px;
}

.library-dialog-picks {
  font-size: 12px;
  color: var(--success, #67c23a);
  font-weight: 500;
}

.library-empty {
  padding: 20px 0;
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

.library-mobile-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 55vh;
  overflow-y: auto;
  padding-right: 2px;
}

.library-mobile-select-bar {
  display: flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line);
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

@media (max-width: 900px) {
  .library-search-input {
    width: 100% !important;
    flex: 1 1 100%;
  }

  .library-delete-btn {
    margin-left: 0;
  }

  .block-header-actions {
    margin-left: 0;
  }
}

</style>
