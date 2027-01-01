<template>
  <div class="backup-page">
    <UiPageHeader title="数据备份与还原" summary="按功能区块备份、导出或从备份包整域还原服务器数据">
      <template #actions>
        <UiButton variant="primary" :size="isMobile ? 'sm' : 'md'" @click="openUploadDialog">
          <template #icon><UiIcon name="upload" :size="14" /></template>
          导入本地备份包 (.zip)
        </UiButton>
        <UiButton variant="default" :size="isMobile ? 'sm' : 'md'" :loading="listLoading" @click="refreshAll">
          <template #icon><UiIcon name="refresh" :size="14" /></template>
          刷新
        </UiButton>
      </template>
    </UiPageHeader>

    <UiStatGrid :cols="3" class="blk">
      <UiStat :value="backups.length" unit="个" label="服务器现有备份" />
      <UiStat :value="totalBackupSizeText" label="备份包总占用" />
      <UiStat :value="latestBackupLabel" label="最近一次备份" />
    </UiStatGrid>

    <!-- 置顶任务进度 / 结果卡片 -->
    <div ref="jobCardRef">
      <UiCard v-if="showJobCard" class="blk job-card">
        <template #header>
          <div class="card-hd">
            <div class="job-title">
              <span>{{ job.kind === 'restore' ? '数据还原任务' : '数据备份任务' }}</span>
              <el-tag v-if="job.running" type="warning" size="small">
                进行中 · {{ phaseLabel(job.phase) }}
              </el-tag>
              <el-tag v-else-if="job.error" type="danger" size="small">未完成</el-tag>
              <el-tag v-else type="success" size="small">已完成</el-tag>
            </div>
            <div class="hd-actions">
              <UiButton v-if="job.running" variant="danger" size="sm" @click="doCancel">
                取消任务
              </UiButton>
              <UiButton v-else variant="text" size="sm" @click="jobCardDismissed = true">
                关闭
              </UiButton>
            </div>
          </div>
        </template>

        <div v-if="job.running" class="job-progress-wrap">
          <UiProgressBar
            :value="job.progress_pct ?? 0"
            :tone="job.kind === 'restore' ? 'warn' : 'brand'"
            size="lg"
            show-text
          />
        </div>

        <div class="job-meta-grid">
          <div class="job-line">
            <span class="k">涉及区块：</span>
            <span>{{ job.domains.map(domainLabel).join('、') || '—' }}</span>
          </div>
          <div v-if="job.source_file" class="job-line">
            <span class="k">来源备份包：</span>
            <span class="mono">{{ job.source_file }}</span>
          </div>
          <div v-if="job.current" class="job-line">
            <span class="k">当前处理：</span>
            <span class="mono">{{ job.current }}</span>
          </div>
          <div v-if="job.tables_total || job.files_total || job.files_done" class="job-line">
            <span class="k">进度统计：</span>
            <span>
              <template v-if="job.tables_total">数据表 {{ job.tables_done || 0 }} / {{ job.tables_total }} · </template>
              <template v-if="job.files_total">文件 {{ job.files_done }} / {{ job.files_total }}</template>
              <template v-else>文件 {{ job.files_done }} 个</template>
              <template v-if="job.bytes_done"> · {{ fmtBytes(job.bytes_done) }}</template>
            </span>
          </div>
        </div>

        <!-- 失败提示 -->
        <el-alert
          v-if="!job.running && job.error"
          type="error"
          :title="job.error"
          :closable="false"
          class="tip-top"
        />

        <!-- 备份完成结果 -->
        <div v-if="!job.running && !job.error && job.kind === 'backup' && job.result_file" class="job-result">
          <el-alert
            type="success"
            :closable="false"
            :title="`备份包已生成：${job.result_file}`"
          />
          <div class="job-result-actions">
            <UiButton variant="primary" size="sm" @click="downloadBackup(job.result_file)">
              <template #icon><UiIcon name="download" :size="14" /></template>
              立即下载
            </UiButton>
            <UiButton variant="default" size="sm" @click="activeTab = 'list'">
              查看备份列表
            </UiButton>
          </div>
        </div>

        <!-- 还原完成结果 -->
        <div v-if="!job.running && !job.error && job.kind === 'restore'" class="job-result">
          <el-alert
            type="success"
            :closable="false"
            :title="restoreResultHeadline"
            :description="restoreResultSubline"
          />
          <el-alert
            v-if="job.domains.includes('server_config')"
            type="warning"
            :closable="false"
            class="tip-top"
            title="已写回服务器配置文件 server_config.yaml"
            description="若备份包与当前服务器的端口、连接密钥（secret_key）、HTTPS 或数据目录不同，请前往系统设置重启服务端以使全部配置完全生效。"
          />
          <div class="job-result-actions">
            <UiButton variant="primary" size="sm" @click="reloadPage">
              <template #icon><UiIcon name="refresh" :size="14" /></template>
              刷新页面以加载最新数据
            </UiButton>
            <UiButton
              v-if="job.domains.includes('accounts')"
              variant="danger"
              size="sm"
              @click="goRelogin"
            >
              去重新登录
            </UiButton>
            <UiButton variant="default" size="sm" @click="activeTab = 'list'">
              查看备份列表
            </UiButton>
          </div>
        </div>

        <el-alert
          v-for="(w, i) in job.warnings"
          :key="i"
          type="warning"
          :title="w"
          :closable="false"
          class="tip-top"
        />
      </UiCard>
    </div>

    <!-- 分段主视图切换 -->
    <div class="tab-bar">
      <UiSegmented v-model="activeTab" :options="tabOptions" />
    </div>

    <!-- 1. 创建备份 -->
    <UiCard v-show="activeTab === 'create'" class="blk">
      <el-alert type="info" :closable="false" class="tip">
        备份包内含密码哈希、密钥等敏感信息，请妥善保存。「大体积」媒体镜像区与「服务器配置文件」默认不勾选，可按需全选或单独勾选。
      </el-alert>

      <div class="toolbar-row">
        <div class="quick-btns">
          <UiButton size="sm" @click="selectAllDomains">全选全部</UiButton>
          <UiButton size="sm" @click="selectNormalDomains">全选常规项 (推荐)</UiButton>
          <UiButton size="sm" @click="selectHeavyDomains">仅选大体积</UiButton>
          <UiButton size="sm" :disabled="!selected.length" @click="clearSelectedDomains">清空</UiButton>
          <span class="sel-count">已选 <b>{{ selected.length }}</b> / {{ domains.length }} 项</span>
        </div>
        <UiSearchInput v-model.trim="domainSearch" placeholder="搜索区块名或说明..." />
      </div>

      <el-checkbox-group v-model="selected">
        <div v-for="grp in groupedCreateDomains" :key="grp.key" class="cat-group">
          <div class="cat-hd">
            <div class="cat-title">
              <span>{{ grp.label }}</span>
              <span class="cat-cnt">已选 {{ grp.selectedCount }} / {{ grp.items.length }}</span>
            </div>
            <div class="cat-actions">
              <UiButton variant="text" size="sm" @click="toggleGroup(grp.items, true)">全选本组</UiButton>
              <UiButton variant="text" size="sm" @click="toggleGroup(grp.items, false)">取消本组</UiButton>
            </div>
          </div>

          <div class="domain-grid">
            <div
              v-for="d in grp.items"
              :key="d.name"
              class="domain-card"
              :class="{ 'is-checked': selectedSet.has(d.name) }"
            >
              <div class="domain-card-top">
                <el-checkbox :value="d.name">
                  <span class="dom-label">{{ d.label }}</span>
                </el-checkbox>
                <div class="dom-badges">
                  <el-tag v-if="d.heavy" type="warning" size="small" effect="plain">大体积</el-tag>
                  <el-tag v-if="d.name === 'server_config'" type="danger" size="small" effect="plain">含密钥</el-tag>
                  <el-tag v-if="d.depends_on?.length" type="info" size="small" effect="plain">
                    依赖: {{ d.depends_on.map(domainLabel).join('、') }}
                  </el-tag>
                </div>
              </div>
              <div v-if="d.description" class="dom-desc">{{ d.description }}</div>
              <div v-if="estimate && estimate[d.name]" class="dom-est">
                <span v-if="estimate[d.name].partial">≥ </span>{{ estimate[d.name].rows }} 行 ·
                <span v-if="estimate[d.name].partial">≥ </span>{{ estimate[d.name].files }} 文件 ·
                {{ estimate[d.name].partial ? '≥' : '≈' }} {{ fmtBytes(estTotal(estimate[d.name])) }}
                <span v-if="estimate[d.name].partial" class="est-partial">(预估未跑完)</span>
              </div>
            </div>
          </div>
        </div>
      </el-checkbox-group>

      <el-empty
        v-if="!groupedCreateDomains.length && domains.length"
        description="没有匹配的备份区块"
        :image-size="60"
      />

      <el-alert
        v-if="createMissingDeps.length"
        type="warning"
        :closable="false"
        class="tip-top"
      >
        <template #title>
          <div class="dep-alert-row">
            <span>{{ createMissingDepText }}</span>
            <UiButton variant="primary" size="sm" @click="addCreateMissingDeps">
              连带勾选依赖项
            </UiButton>
          </div>
        </template>
      </el-alert>

      <div class="create-footer">
        <div class="create-left">
          <el-input
            v-model="note"
            placeholder="备份备注（可选，例如：期中考试前全量备份）"
            maxlength="200"
            clearable
            class="note-input"
          />
          <div v-if="estimateSummary" class="est-summary">
            预估合计：{{ estimateSummary.rows }} 行 · {{ estimateSummary.files }} 文件 ·
            {{ estimateSummary.partial ? '≥' : '≈' }} <b>{{ fmtBytes(estimateSummary.bytes) }}</b>
          </div>
        </div>
        <div class="create-actions">
          <UiButton
            variant="default"
            :loading="estimating"
            :disabled="!selected.length"
            @click="doEstimate"
          >
            预估体积
          </UiButton>
          <UiButton
            variant="primary"
            :disabled="!selected.length || job.running"
            @click="doCreate"
          >
            立即备份 ({{ selected.length }} 项)
          </UiButton>
        </div>
      </div>
    </UiCard>

    <!-- 2. 备份列表与还原 -->
    <UiCard v-show="activeTab === 'list'" class="blk">
      <div class="toolbar-row">
        <UiSegmented
          v-model="listModeFilter"
          size="sm"
          :options="[
            { label: '全部', value: 'all' },
            { label: '手动', value: 'manual' },
            { label: '定时', value: 'auto' },
            { label: '保护备份', value: 'safety' },
          ]"
        />
        <UiSearchInput v-model.trim="listSearch" placeholder="搜索文件名、备注或区块..." />
      </div>

      <el-table
        v-if="!isMobile"
        :data="filteredBackups"
        v-loading="listLoading"
        stripe
        style="width: 100%"
      >
        <el-table-column prop="file" label="备份文件" min-width="230" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ row.file }}</span>
          </template>
        </el-table-column>
        <el-table-column label="来源" width="96">
          <template #default="{ row }">
            <el-tag
              size="small"
              effect="plain"
              :type="row.mode === 'auto' ? 'info' : row.mode === 'safety' ? 'warning' : 'success'"
            >
              {{ modeLabel(row.mode) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="165" />
        <el-table-column label="体积与内容" width="165">
          <template #default="{ row }">
            <div class="size-cell">
              <span class="size-main">{{ fmtBytes(row.bytes) }}</span>
              <span v-if="row.readable" class="size-sub">
                {{ row.total_rows || 0 }} 行 · {{ row.total_files || 0 }} 文件
              </span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="包含区块" min-width="220">
          <template #default="{ row }">
            <template v-if="row.readable">
              <div class="dom-tag-wrap">
                <el-tag
                  v-for="n in row.domains.slice(0, 3)"
                  :key="n"
                  size="small"
                  effect="plain"
                  class="dom-tag"
                >
                  {{ domainLabel(n) }}
                </el-tag>
                <el-popover
                  v-if="row.domains.length > 3"
                  placement="top"
                  :width="320"
                  trigger="hover"
                >
                  <template #reference>
                    <el-tag size="small" type="info" effect="plain" class="dom-tag more-tag">
                      +{{ row.domains.length - 3 }} 项 (共 {{ row.domains.length }})
                    </el-tag>
                  </template>
                  <div class="pop-tags">
                    <el-tag
                      v-for="n in row.domains"
                      :key="n"
                      size="small"
                      effect="plain"
                      class="dom-tag"
                    >
                      {{ domainLabel(n) }}
                    </el-tag>
                  </div>
                </el-popover>
              </div>
            </template>
            <el-tag v-else type="danger" size="small">manifest 不可读</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="note" label="备注" min-width="130" show-overflow-tooltip />
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <UiButton
                variant="primary"
                size="sm"
                :disabled="!row.readable || job.running"
                @click="openWizard(row.file)"
              >
                还原
              </UiButton>
              <UiButton variant="text" size="sm" @click="downloadBackup(row.file)">下载</UiButton>
              <UiButton
                variant="text"
                size="sm"
                :disabled="job.running && job.source_file === row.file"
                @click="doDelete(row.file)"
              >
                删除
              </UiButton>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <div v-else v-loading="listLoading" class="mobile-card-list">
        <MobileListCard v-for="row in filteredBackups" :key="row.file">
          <template #title><span class="mono">{{ row.file }}</span></template>
          <template #status>
            <el-tag
              size="small"
              effect="plain"
              :type="row.mode === 'auto' ? 'info' : row.mode === 'safety' ? 'warning' : 'success'"
            >
              {{ modeLabel(row.mode) }}
            </el-tag>
          </template>
          <template #meta>
            <span>{{ row.created_at }}</span>
            <span>{{ fmtBytes(row.bytes) }}</span>
            <span v-if="row.readable">{{ row.total_rows || 0 }} 行 · {{ row.total_files || 0 }} 文件</span>
            <span v-if="row.note">备注：{{ row.note }}</span>
          </template>
          <template #extra>
            <div class="mobile-domains">
              <template v-if="row.readable">
                <el-tag
                  v-for="n in row.domains.slice(0, 4)"
                  :key="n"
                  size="small"
                  effect="plain"
                  class="dom-tag"
                >
                  {{ domainLabel(n) }}
                </el-tag>
                <el-tag v-if="row.domains.length > 4" size="small" type="info" effect="plain" class="dom-tag">
                  +{{ row.domains.length - 4 }} 项
                </el-tag>
              </template>
              <el-tag v-else type="danger" size="small">manifest 不可读</el-tag>
            </div>
          </template>
          <template #actions>
            <div class="mobile-backup-actions">
              <UiButton
                variant="primary"
                size="sm"
                :disabled="!row.readable || job.running"
                @click="openWizard(row.file)"
              >
                还原
              </UiButton>
              <UiButton variant="text" size="sm" @click="downloadBackup(row.file)">下载</UiButton>
              <UiButton
                variant="text"
                size="sm"
                :disabled="job.running && job.source_file === row.file"
                @click="doDelete(row.file)"
              >
                删除
              </UiButton>
            </div>
          </template>
        </MobileListCard>
      </div>

      <el-empty
        v-if="!filteredBackups.length && !listLoading"
        :description="backups.length ? '没有符合筛选条件的备份包' : '暂无备份包，可点击上方切换创建备份或导入本地备份包'"
        :image-size="64"
      />
    </UiCard>

    <!-- 上传 / 导入本地备份包弹窗 -->
    <el-dialog
      v-model="uploadDlg.visible"
      title="导入本地备份包"
      :width="isMobile ? '94%' : '500px'"
      :close-on-click-modal="!uploadDlg.uploading"
      :close-on-press-escape="!uploadDlg.uploading"
    >
      <div
        class="drop-zone"
        :class="{ 'is-drag': uploadDlg.dragging, 'is-disabled': uploadDlg.uploading }"
        @dragover.prevent="uploadDlg.dragging = true"
        @dragleave.prevent="uploadDlg.dragging = false"
        @drop.prevent="onDropFile"
        @click="!uploadDlg.uploading && fileInput?.click()"
      >
        <UiIcon name="upload" :size="28" class="drop-icon" />
        <div v-if="!uploadDlg.file" class="drop-text">
          <div class="drop-title">点击选择或拖拽 .zip 备份包到此处</div>
          <div class="drop-sub">支持中文文件名或带括号文件名；上传时会自动校验 manifest 合法性</div>
        </div>
        <div v-else class="drop-text">
          <div class="drop-title mono">{{ uploadDlg.file.name }}</div>
          <div class="drop-sub">{{ fmtBytes(uploadDlg.file.size) }} · 点击可重新选择文件</div>
        </div>
      </div>
      <input ref="fileInput" type="file" accept=".zip" style="display: none" @change="onFilePicked" />

      <div v-if="uploadDlg.uploading" class="upload-prog">
        <div class="upload-prog-lbl">正在上传并校验备份包...</div>
        <UiProgressBar :value="uploadDlg.pct" tone="brand" size="md" show-text />
      </div>

      <div class="wiz-safety">
        <el-checkbox v-model="uploadDlg.openWizardAfter" :disabled="uploadDlg.uploading">
          上传完成后立即打开还原向导
        </el-checkbox>
      </div>

      <template #footer>
        <UiButton variant="default" :disabled="uploadDlg.uploading" @click="uploadDlg.visible = false">
          取消
        </UiButton>
        <UiButton
          variant="primary"
          :loading="uploadDlg.uploading"
          :disabled="!uploadDlg.file"
          @click="submitUpload"
        >
          上传备份包
        </UiButton>
      </template>
    </el-dialog>

    <!-- 还原向导弹窗 -->
    <el-dialog
      v-model="wizard.visible"
      title="从备份包还原"
      :width="isMobile ? '95%' : '700px'"
      :close-on-click-modal="false"
    >
      <div v-loading="wizard.loading">
        <template v-if="wizard.report">
          <div class="wiz-meta-card">
            <div><b>备份包：</b><span class="mono">{{ wizard.file }}</span></div>
            <div class="wiz-meta-sub">
              <span>创建时间：{{ wizard.report.manifest.created_at || '—' }}</span>
              <span>来源：{{ modeLabel(wizard.report.manifest.mode) }}</span>
              <span v-if="wizard.report.manifest.server_version">
                源版本：{{ wizard.report.manifest.server_version }}
              </span>
              <span v-if="wizard.report.manifest.note">
                备注：{{ wizard.report.manifest.note }}
              </span>
            </div>
          </div>

          <el-alert
            v-for="(e, i) in wizard.report.compat_errors"
            :key="'e' + i"
            type="error"
            :title="e"
            :closable="false"
            class="tip"
          />
          <el-alert
            v-for="(w, i) in wizardStaticWarnings"
            :key="'sw' + i"
            type="warning"
            :title="w"
            :closable="false"
            class="tip"
          />
          <el-alert
            v-if="wizard.report.complete_restore === false && missingDepSummary.length"
            type="warning"
            :closable="false"
            class="tip"
            title="当前备份包未包含部分关联依赖区块"
            :description="missingDepSummary.join('；')"
          />

          <el-alert
            type="error"
            :closable="false"
            class="tip"
            title="整域覆盖警告：所选区块在本服务器的现有数据（含对应文件资产）将被清空后替换为备份包内容，不做增量合并。"
          />

          <div class="wiz-sel-bar">
            <span class="sel-count">选择要还原的区块：已选 <b>{{ wizard.domains.length }}</b> / {{ wizardDomains.length }} 项</span>
            <div class="quick-btns">
              <UiButton size="sm" @click="wizardSelectAll">全选</UiButton>
              <UiButton size="sm" @click="wizard.domains = []">全不选</UiButton>
            </div>
          </div>

          <el-checkbox-group v-model="wizard.domains">
            <div class="wiz-grid">
              <div
                v-for="d in wizardDomains"
                :key="d.name"
                class="domain-card"
                :class="{ 'is-checked': wizardSelectedSet.has(d.name) }"
              >
                <div class="domain-card-top">
                  <el-checkbox :value="d.name">
                    <span class="dom-label">{{ domainLabel(d.name) }}</span>
                  </el-checkbox>
                  <el-tag
                    v-if="d.rows === 0 && d.targetRows !== null && d.targetRows > 0"
                    type="warning"
                    size="small"
                    effect="plain"
                  >
                    将清空现有数据
                  </el-tag>
                </div>
                <div class="wiz-counts">
                  <span>包内：<b>{{ d.rows }}</b> 行 · <b>{{ d.files }}</b> 文件</span>
                  <span v-if="d.targetRows !== null" class="target-cnt">
                    当前服务器：<b>{{ d.targetRows }}</b> 行
                  </span>
                </div>
              </div>
            </div>
          </el-checkbox-group>

          <el-alert
            v-if="selectionMissingDeps.length"
            type="warning"
            :closable="false"
            class="tip-top"
          >
            <template #title>
              <div class="dep-alert-row">
                <span>{{ selectionDepText }}</span>
                <UiButton variant="primary" size="sm" @click="addWizardMissingDeps">
                  补选依赖域
                </UiButton>
              </div>
            </template>
          </el-alert>

          <el-alert
            v-if="wizardSelectedSet.has('accounts')"
            type="warning"
            :closable="false"
            class="tip-top"
            title="已勾选「账号与安全」：还原完成后当前登录凭据可能会失效，需要重新登录。"
          />
          <el-alert
            v-if="wizardSelectedSet.has('server_config')"
            type="warning"
            :closable="false"
            class="tip-top"
            title="已勾选「服务器配置文件」：将替换本机 server_config.yaml（含 secret_key / JWT 密钥），所有客户端与管理员会话均需重新认证。"
          />

          <div class="wiz-safety">
            <el-checkbox v-model="wizard.safety">
              还原前自动对受影响区块生成「保护备份（后悔药）」（强烈建议保留）
            </el-checkbox>
          </div>
          <el-alert
            v-if="!wizard.safety"
            type="warning"
            :closable="false"
            class="tip"
            title="已关闭保护备份：若还原错误将无法一键回滚到当前数据！"
          />

          <div class="wiz-confirm">
            <span>输入 <b>IMPORT</b> 确认执行还原：</span>
            <el-input v-model="wizard.confirm" placeholder="IMPORT" style="width: 170px" />
          </div>
        </template>
      </div>
      <template #footer>
        <UiButton variant="default" @click="wizard.visible = false">取消</UiButton>
        <UiButton variant="danger" :disabled="!wizardCanSubmit" @click="submitRestore">
          开始还原 ({{ wizard.domains.length }} 项)
        </UiButton>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  cancelBackupJob, createBackup, deleteBackup, downloadBackup, estimateBackup,
  getBackupDomains, getBackupJob, inspectBackup, listBackups,
  restoreBackup, uploadBackup,
  type BackupDomainInfo, type BackupEstimate, type BackupItem, type BackupJob,
  type InspectReport,
} from '@/api/backup'
import UiPageHeader from '@/components/ui/UiPageHeader.vue'
import UiStatGrid from '@/components/ui/UiStatGrid.vue'
import UiStat from '@/components/ui/UiStat.vue'
import UiSegmented from '@/components/ui/UiSegmented.vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiProgressBar from '@/components/ui/UiProgressBar.vue'
import UiSearchInput from '@/components/ui/UiSearchInput.vue'
import UiIcon from '@/components/ui/UiIcon.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'

const isMobile = useIsMobile(900)

const PHASES: Record<string, string> = {
  collect: '收集文件资产',
  safety_backup: '生成还原前保护备份',
  db: '写入数据库',
  server_config: '写回配置文件',
  files: '写入文件资产',
  post: '刷新服务状态',
  done: '已完成',
}

const CATEGORY_ORDER: { key: string; label: string }[] = [
  { key: 'teaching', label: '教学与学生数据' },
  { key: 'control', label: '管控与文件业务' },
  { key: 'system', label: '账号、运维与配置' },
  { key: 'media', label: '大体积媒体与镜像' },
]

const activeTab = ref<'create' | 'list'>('create')
const domains = ref<BackupDomainInfo[]>([])
const selected = ref<string[]>([])
const domainSearch = ref('')
const estimate = ref<Record<string, BackupEstimate> | null>(null)
const estimating = ref(false)
const note = ref('')

const backups = ref<BackupItem[]>([])
const listLoading = ref(false)
const listModeFilter = ref<'all' | 'manual' | 'auto' | 'safety'>('all')
const listSearch = ref('')

const jobCardRef = ref<HTMLElement>()
const jobCardDismissed = ref(false)
const awaitingJobStart = ref(false)
const job = ref<BackupJob>({
  running: false, kind: '', phase: '', domains: [], source_file: '', safety_file: '',
  current: '', tables_done: 0, tables_total: 0, files_done: 0, files_total: 0,
  bytes_done: 0, bytes_total: 0, progress_pct: 0,
  warnings: [], started_at: '', finished_at: '', error: '', result_file: '', detail: {},
})

const fileInput = ref<HTMLInputElement>()
const uploadDlg = reactive({
  visible: false,
  dragging: false,
  uploading: false,
  pct: 0,
  file: null as File | null,
  openWizardAfter: true,
})

const wizard = reactive({
  visible: false,
  loading: false,
  file: '',
  report: null as InspectReport | null,
  domains: [] as string[],
  safety: true,
  confirm: '',
})

const tabOptions = computed(() => [
  { label: '创建备份', value: 'create' },
  { label: `备份列表与还原 (${backups.value.length})`, value: 'list' },
])

const showJobCard = computed(() =>
  Boolean(job.value.kind) && (job.value.running || !jobCardDismissed.value),
)

const totalBackupSizeText = computed(() => {
  const sum = backups.value.reduce((acc, b) => acc + (b.bytes || 0), 0)
  return fmtBytes(sum)
})

const latestBackupLabel = computed(() => {
  const first = backups.value[0]
  if (!first) return '暂无'
  const raw = first.created_at || ''
  if (!raw) return first.file
  return raw.replace('T', ' ').slice(5, 16)
})

const selectedSet = computed(() => new Set(selected.value))
const wizardSelectedSet = computed(() => new Set(wizard.domains))

function domainLabel(name: string): string {
  return domains.value.find((d) => d.name === name)?.label || name
}

function modeLabel(mode: string): string {
  if (mode === 'auto') return '定时'
  if (mode === 'safety') return '保护备份'
  if (mode === 'manual') return '手动'
  return mode || '—'
}

function phaseLabel(phase: string): string {
  return PHASES[phase] || phase || '准备中'
}

function estTotal(e: BackupEstimate): number {
  return (e.bytes || 0) + (e.db_bytes || 0)
}

function fmtBytes(n: number): string {
  if (!n) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${units[i]}`
}

const groupedCreateDomains = computed(() => {
  const kw = domainSearch.value.trim().toLowerCase()
  const filtered = domains.value.filter((d) => {
    if (!kw) return true
    return (
      d.label.toLowerCase().includes(kw) ||
      d.name.toLowerCase().includes(kw) ||
      (d.description || '').toLowerCase().includes(kw)
    )
  })
  const byCat: Record<string, BackupDomainInfo[]> = {}
  for (const d of filtered) {
    const k = d.category || (d.heavy ? 'media' : 'system')
    if (!byCat[k]) byCat[k] = []
    byCat[k].push(d)
  }
  return CATEGORY_ORDER
    .map((c) => {
      const items = byCat[c.key] || []
      return {
        key: c.key,
        label: c.label,
        items,
        selectedCount: items.filter((i) => selectedSet.value.has(i.name)).length,
      }
    })
    .filter((g) => g.items.length > 0)
})

const createMissingDeps = computed(() => {
  const missing = new Set<string>()
  const pairs: string[] = []
  for (const name of selected.value) {
    const dom = domains.value.find((d) => d.name === name)
    for (const dep of dom?.depends_on || []) {
      if (!selectedSet.value.has(dep) && domains.value.some((d) => d.name === dep)) {
        missing.add(dep)
        pairs.push(`「${domainLabel(name)}」依赖「${domainLabel(dep)}」`)
      }
    }
  }
  return Array.from(missing).map((dep, idx) => ({ dep, text: pairs[idx] || domainLabel(dep) }))
})

const createMissingDepText = computed(() => {
  const names = createMissingDeps.value.map((x) => `「${domainLabel(x.dep)}」`).join('、')
  return `当前勾选存在未同时选中的依赖区块：${names}（建议一并备份以保证关联数据完整）`
})

function addCreateMissingDeps() {
  const add = createMissingDeps.value.map((x) => x.dep)
  selected.value = Array.from(new Set([...selected.value, ...add]))
}

function selectAllDomains() {
  selected.value = domains.value.map((d) => d.name)
}

function selectNormalDomains() {
  selected.value = domains.value
    .filter((d) => !d.heavy && d.name !== 'server_config')
    .map((d) => d.name)
}

function selectHeavyDomains() {
  selected.value = domains.value.filter((d) => d.heavy).map((d) => d.name)
}

function clearSelectedDomains() {
  selected.value = []
}

function toggleGroup(items: BackupDomainInfo[], check: boolean) {
  const names = items.map((i) => i.name)
  if (check) {
    selected.value = Array.from(new Set([...selected.value, ...names]))
  } else {
    const drop = new Set(names)
    selected.value = selected.value.filter((n) => !drop.has(n))
  }
}

const estimateSummary = computed(() => {
  if (!estimate.value) return null
  let rows = 0
  let files = 0
  let bytes = 0
  let partial = false
  let hasAny = false
  for (const name of selected.value) {
    const e = estimate.value[name]
    if (!e) continue
    hasAny = true
    rows += e.rows || 0
    files += e.files || 0
    bytes += estTotal(e)
    partial = partial || Boolean(e.partial)
  }
  return hasAny ? { rows, files, bytes, partial } : null
})

const filteredBackups = computed(() => {
  const kw = listSearch.value.trim().toLowerCase()
  return backups.value.filter((b) => {
    if (listModeFilter.value !== 'all' && b.mode !== listModeFilter.value) return false
    if (!kw) return true
    if (b.file.toLowerCase().includes(kw)) return true
    if ((b.note || '').toLowerCase().includes(kw)) return true
    return (b.domains || []).some((n) => domainLabel(n).toLowerCase().includes(kw))
  })
})

const restoreResultHeadline = computed(() => {
  const d = job.value.detail || {}
  const cRows = Number(d.classroom?.rows || 0)
  const nRows = Number(d.netguard?.rows || 0)
  const fDeleted = Number(d.files?.deleted || 0)
  const fRestored = Number(d.files?.restored || 0)
  const parts = [`已完成 ${job.value.domains.length} 个区块还原`, `写入数据库 ${cRows + nRows} 行`]
  if (fDeleted || fRestored) {
    parts.push(`清理旧文件 ${fDeleted} 个、恢复文件 ${fRestored} 个`)
  }
  return parts.join('：')
})

const restoreResultSubline = computed(() => {
  const sf = job.value.safety_file || job.value.detail?.safety_file
  const warnN = job.value.warnings?.length || 0
  const items: string[] = []
  if (sf) items.push(`已生成还原前保护备份：${sf}`)
  if (warnN) items.push(`包含 ${warnN} 条注意事项，请查看下方提示`)
  items.push('建议点击下方「刷新页面以加载最新数据」以清除前端缓存。')
  return items.join('；')
})

const backupsGuard = createLatestRequest()
const estimateGuard = createLatestRequest()
const inspectGuard = createLatestRequest()
const pollGuard = createLatestRequest()

async function loadDomains() {
  try {
    domains.value = await getBackupDomains()
    if (!selected.value.length) {
      selectNormalDomains()
    }
  } catch {
    ElMessage.error('加载备份区块失败')
  }
}

async function loadBackups() {
  const token = backupsGuard.next()
  listLoading.value = true
  try {
    const list = await listBackups()
    if (!backupsGuard.isCurrent(token)) return
    backups.value = list
  } catch {
    if (!backupsGuard.isCurrent(token)) return
    ElMessage.error('加载备份列表失败')
  } finally {
    if (backupsGuard.isCurrent(token)) listLoading.value = false
  }
}

async function refreshAll() {
  await Promise.all([loadDomains(), loadBackups(), pollJob()])
}

async function doEstimate() {
  const token = estimateGuard.next()
  estimating.value = true
  try {
    const res = await estimateBackup(selected.value)
    if (!estimateGuard.isCurrent(token)) return
    estimate.value = res
  } catch (e: any) {
    if (!estimateGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '预估体积失败')
  } finally {
    if (estimateGuard.isCurrent(token)) estimating.value = false
  }
}

function scrollToJobCard() {
  window.setTimeout(() => {
    jobCardRef.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }, 60)
}

async function doCreate() {
  const heavyChosen = domains.value.filter((d) => d.heavy && selected.value.includes(d.name))
  if (heavyChosen.length) {
    try {
      await ElMessageBox.confirm(
        `已勾选大体积区块：${heavyChosen.map((d) => d.label).join('、')}，备份包可能非常大且耗时较长，确认继续？`,
        '大体积备份提醒', { type: 'warning' },
      )
    } catch {
      return
    }
  }
  try {
    await createBackup(selected.value, note.value)
    awaitingJobStart.value = true
    jobCardDismissed.value = false
    ElMessage.success('备份任务已启动')
    scrollToJobCard()
    ensurePolling(1200)
    await pollJob()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '启动备份失败')
  }
}

async function doCancel() {
  try {
    await cancelBackupJob()
    ElMessage.info('已发送取消请求')
  } catch {
    ElMessage.error('取消失败')
  }
}

async function doDelete(name: string) {
  try {
    await ElMessageBox.confirm(`确认删除备份「${name}」？此操作不可恢复。`, '删除备份', { type: 'warning' })
  } catch {
    return
  }
  try {
    await deleteBackup(name)
    ElMessage.success('已删除')
    await loadBackups()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '删除失败')
  }
}

function openUploadDialog() {
  uploadDlg.file = null
  uploadDlg.pct = 0
  uploadDlg.dragging = false
  uploadDlg.uploading = false
  uploadDlg.openWizardAfter = true
  uploadDlg.visible = true
}

function pickUploadFile(f: File | undefined) {
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.zip')) {
    ElMessage.error('仅支持 .zip 备份包')
    return
  }
  uploadDlg.file = f
}

function onFilePicked(e: Event) {
  const input = e.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  pickUploadFile(f)
}

function onDropFile(e: DragEvent) {
  uploadDlg.dragging = false
  if (uploadDlg.uploading) return
  pickUploadFile(e.dataTransfer?.files?.[0])
}

async function submitUpload() {
  if (!uploadDlg.file) return
  uploadDlg.uploading = true
  uploadDlg.pct = 0
  try {
    const res = await uploadBackup(uploadDlg.file, (pct) => { uploadDlg.pct = pct })
    uploadDlg.pct = 100
    uploadDlg.visible = false
    ElMessage.success(
      res.renamed ? `已导入备份包（已安全重命名为 ${res.file}）` : `已导入备份包：${res.file}`,
    )
    activeTab.value = 'list'
    await loadBackups()
    if (uploadDlg.openWizardAfter) {
      await openWizard(res.file)
    }
  } catch (err: any) {
    ElMessage.error(err?.response?.data?.detail || '上传失败')
  } finally {
    uploadDlg.uploading = false
  }
}

async function openWizard(file: string) {
  const token = inspectGuard.next()
  wizard.file = file
  wizard.report = null
  wizard.domains = []
  wizard.safety = true
  wizard.confirm = ''
  wizard.visible = true
  wizard.loading = true
  try {
    const report = await inspectBackup(file)
    if (!inspectGuard.isCurrent(token) || !wizard.visible) return
    wizard.report = report
    const known = new Set(domains.value.map((d) => d.name))
    wizard.domains = report.manifest.domains
      .map((d) => d.name)
      .filter((n) => known.has(n))
  } catch (e: any) {
    if (!inspectGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '备份包预检失败')
    wizard.visible = false
  } finally {
    if (inspectGuard.isCurrent(token)) wizard.loading = false
  }
}

const wizardDomains = computed(() => {
  if (!wizard.report) return []
  const known = new Set(domains.value.map((d) => d.name))
  const targets = wizard.report.target_counts || {}
  return wizard.report.manifest.domains
    .filter((d) => known.has(d.name))
    .map((d) => ({
      name: d.name,
      rows: (d.tables || []).reduce((s, t) => s + (t.rows || 0), 0),
      files: (d.files || []).reduce((s, f) => s + (f.count || 0), 0),
      targetRows: typeof targets[d.name]?.rows === 'number' ? targets[d.name].rows : null,
    }))
})

function wizardSelectAll() {
  wizard.domains = wizardDomains.value.map((d) => d.name)
}

/** 过滤掉与勾选交互重复的 accounts/server_config 与依赖告警，由下方随勾选实时提示。 */
const wizardStaticWarnings = computed(() => {
  const raw = wizard.report?.warnings || []
  return raw.filter((w) =>
    !w.includes('账号与安全') &&
    !w.includes('服务器配置文件') &&
    !w.includes('依赖「') &&
    !w.includes('依赖域'),
  )
})

const missingDepSummary = computed(() => {
  const deps = wizard.report?.missing_dependencies
  if (!deps || typeof deps !== 'object') return []
  return Object.entries(deps)
    .filter(([dom, list]) => wizardSelectedSet.value.has(dom) && Array.isArray(list) && list.length > 0)
    .map(([dom, list]) => `「${domainLabel(dom)}」缺少依赖域：${list.map(domainLabel).join('、')}`)
})

const selectionMissingDeps = computed(() => {
  if (!wizard.report) return []
  const manifestNames = new Set((wizard.report.manifest.domains || []).map((d) => d.name))
  const chosen = wizardSelectedSet.value
  const missing = new Set<string>()
  for (const name of wizard.domains) {
    const deps = domains.value.find((d) => d.name === name)?.depends_on || []
    for (const dep of deps) {
      if (manifestNames.has(dep) && !chosen.has(dep)) {
        missing.add(dep)
      }
    }
  }
  return Array.from(missing)
})

const selectionDepText = computed(() => {
  const names = selectionMissingDeps.value.map((d) => `「${domainLabel(d)}」`).join('、')
  return `当前勾选存在未同时还原的依赖域：${names}（为防关联数据错位，建议一并勾选）`
})

function addWizardMissingDeps() {
  wizard.domains = Array.from(new Set([...wizard.domains, ...selectionMissingDeps.value]))
}

const wizardCanSubmit = computed(() =>
  !!wizard.report &&
  !wizard.report.compat_errors.length &&
  wizard.domains.length > 0 &&
  wizard.confirm.trim() === 'IMPORT',
)

async function submitRestore() {
  try {
    await restoreBackup({
      file: wizard.file,
      domains: wizard.domains,
      confirm: wizard.confirm.trim(),
      safety_backup: wizard.safety,
    })
    wizard.visible = false
    awaitingJobStart.value = true
    jobCardDismissed.value = false
    ElMessage.success('还原任务已启动')
    scrollToJobCard()
    ensurePolling(1200)
    await pollJob()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '启动还原失败')
  }
}

function reloadPage() {
  window.location.reload()
}

function goRelogin() {
  window.location.href = '/login'
}

let wasRunning = false
let lastNotifiedJobKey = ''
let pollTimer: number | undefined

function ensurePolling(intervalMs = 1200) {
  if (pollTimer !== undefined) return
  pollTimer = window.setInterval(() => {
    pollJob()
  }, intervalMs)
}

function stopPolling() {
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
}

function onJobFinished(j: BackupJob) {
  if (j.error) {
    ElMessage.error(`${j.kind === 'restore' ? '还原' : '备份'}未完成：${j.error}`)
    return
  }
  if (j.kind === 'backup') {
    ElMessage.success(`备份完成：${j.result_file}`)
    return
  }
  if (j.domains.includes('accounts')) {
    ElMessageBox.confirm(
      '还原完成。已还原「账号与安全」，当前登录凭据可能失效，建议立即重新登录。',
      '还原完成', { confirmButtonText: '去重新登录', cancelButtonText: '稍后', type: 'success' },
    )
      .then(() => { goRelogin() })
      .catch(() => {})
    return
  }
  const warn = j.warnings.length ? `（含 ${j.warnings.length} 条注意事项，详见上方结果卡片）` : ''
  ElMessageBox.confirm(
    `数据还原已完成${warn}。是否立即刷新页面以重新加载最新数据？`,
    '还原完成',
    { confirmButtonText: '立即刷新页面', cancelButtonText: '稍后', type: 'success' },
  )
    .then(() => { reloadPage() })
    .catch(() => {})
}

async function pollJob() {
  const token = pollGuard.next()
  try {
    const j = await getBackupJob()
    if (!pollGuard.isCurrent(token)) return
    if (j.running) {
      awaitingJobStart.value = false
      jobCardDismissed.value = false
      ensurePolling(1200)
    } else {
      stopPolling()
      const finishedKey = `${j.kind}|${j.started_at}|${j.finished_at}|${j.error}|${j.result_file}`
      if ((wasRunning || awaitingJobStart.value) && j.kind && j.finished_at) {
        awaitingJobStart.value = false
        if (finishedKey !== lastNotifiedJobKey) {
          lastNotifiedJobKey = finishedKey
          jobCardDismissed.value = false
          onJobFinished(j)
          loadBackups()
        }
      } else {
        awaitingJobStart.value = false
      }
    }
    wasRunning = j.running
    job.value = j
  } catch {
    // 轮询偶发失败静默忽略
  }
}

onMounted(() => {
  refreshAll()
})

onActivated(() => {
  loadBackups()
  pollJob()
})

onDeactivated(() => {
  stopPolling()
})

onUnmounted(() => {
  stopPolling()
})
</script>

<style scoped lang="scss">
.backup-page {
  padding: 0;
}

.blk {
  margin-bottom: 16px;
}

.tab-bar {
  margin-bottom: 14px;
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;

  .hd-actions {
    display: flex;
    gap: 8px;
  }
}

.job-card {
  border-color: color-mix(in srgb, var(--brand) 32%, var(--line));
}

.job-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 700;
  color: var(--ink-900);
}

.job-progress-wrap {
  margin-bottom: 12px;
}

.job-meta-grid {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.job-line {
  font-size: 13px;
  color: var(--ink-700);
  word-break: break-word;

  .k {
    color: var(--ink-400);
  }
}

.job-result {
  margin-top: 12px;
}

.job-result-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.tip {
  margin-bottom: 12px;
}

.tip-top {
  margin-top: 12px;
}

.toolbar-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}

.quick-btns {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sel-count {
  font-size: 13px;
  color: var(--ink-500);

  b {
    color: var(--ink-900);
  }
}

.cat-group {
  margin-bottom: 18px;

  &:last-child {
    margin-bottom: 8px;
  }
}

.cat-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--line-soft);
}

.cat-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 14px;
  font-weight: 700;
  color: var(--ink-900);
}

.cat-cnt {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-400);
}

.cat-actions {
  display: flex;
  gap: 4px;
}

.domain-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
}

.wiz-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(270px, 1fr));
  gap: 10px;
  max-height: 320px;
  overflow-y: auto;
  padding: 2px;
}

.domain-card {
  border: 1px solid var(--line);
  background: var(--surface-2);
  border-radius: 10px;
  padding: 10px 12px;
  transition: border-color 0.16s, background 0.16s;
  min-width: 0;

  &.is-checked {
    border-color: var(--brand);
    background: color-mix(in srgb, var(--brand) 7%, var(--surface));
  }
}

.domain-card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 6px;
  flex-wrap: wrap;
}

.dom-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.dom-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.dom-desc {
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink-500);
  margin: 4px 0 0 22px;
}

.dom-est,
.wiz-counts {
  font-size: 12px;
  color: var(--ink-400);
  margin: 6px 0 0 22px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;

  b {
    color: var(--ink-700);
  }
}

.target-cnt {
  color: var(--ink-500);
}

.est {
  font-size: 12px;
  color: var(--ink-400);
}

.est-partial {
  color: var(--warn);
}

.dep-alert-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.create-footer {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line-soft);
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.create-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  flex: 1;
  min-width: 240px;
}

.note-input {
  width: 100%;
  max-width: 340px;
}

.est-summary {
  font-size: 13px;
  color: var(--ink-600);

  b {
    color: var(--ink-900);
  }
}

.create-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12.5px;
}

.size-cell {
  display: flex;
  flex-direction: column;
  line-height: 1.35;

  .size-main {
    font-weight: 600;
    color: var(--ink-900);
  }

  .size-sub {
    font-size: 12px;
    color: var(--ink-400);
  }
}

.dom-tag-wrap,
.pop-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.dom-tag {
  margin: 0;
}

.more-tag {
  cursor: pointer;
}

.row-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.sched-days-wrap,
.sched-scope-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.sched-custom-box {
  border: 1px solid var(--line);
  background: var(--surface-2);
  border-radius: 10px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sched-domain-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 6px 12px;
}

.drop-zone {
  border: 2px dashed var(--line);
  background: var(--surface-2);
  border-radius: 12px;
  padding: 28px 18px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 10px;
  cursor: pointer;
  transition: border-color 0.16s, background 0.16s;

  &:hover:not(.is-disabled),
  &.is-drag {
    border-color: var(--brand);
    background: color-mix(in srgb, var(--brand) 7%, var(--surface));
  }

  &.is-disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
}

.drop-icon {
  color: var(--brand);
}

.drop-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-900);
  word-break: break-all;
}

.drop-sub {
  font-size: 12px;
  color: var(--ink-400);
  margin-top: 4px;
}

.upload-prog {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;

  .upload-prog-lbl {
    font-size: 12px;
    color: var(--ink-500);
  }
}

.wiz-meta-card {
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  font-size: 13px;
  color: var(--ink-700);
}

.wiz-meta-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--ink-500);
}

.wiz-sel-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.wiz-safety {
  margin: 12px 0 8px;
}

.wiz-confirm {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
  font-size: 13px;
  color: var(--ink-700);
}

.mobile-card-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mobile-domains {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.mobile-backup-actions {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
}
</style>
