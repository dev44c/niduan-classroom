<template>
  <div class="settings-page">
    <UiPageHeader title="系统设置" />

    <!-- 右侧浮动目录导航 -->
    <nav class="settings-toc">
      <div
        v-for="item in tocItems"
        :key="item.id"
        class="settings-toc-item"
        :class="{ active: activeSection === item.id }"
        @click="scrollToSection(item.id)"
      >
        {{ item.label }}
      </div>
    </nav>

    <el-row v-if="authStore.isAdmin" :gutter="20">
      <el-col :xs="24" :md="12">
        <UiCard id="section-server" title="服务器信息">

          <el-descriptions :column="1" border>
            <el-descriptions-item label="服务器地址">
              {{ serverHost }}:{{ serverPort }}
            </el-descriptions-item>
            <el-descriptions-item label="连接密钥">
              <el-tag :type="secretKeySet ? 'success' : 'warning'">
                {{ secretKeySet ? '已配置' : '未配置' }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="在线设备">
              {{ onlineCount }} / {{ totalCount }}
            </el-descriptions-item>
          </el-descriptions>

          <div style="margin-top: 16px; display: flex; align-items: center; gap: 12px; flex-wrap: wrap;">
            <el-button
              type="danger"
              :icon="RefreshIcon"
              :loading="restartButtonLoading"
              @click="onClickRestart"
            >
              重启服务器
            </el-button>
            <el-button :icon="SettingIcon" @click="serverConfigVisible = true">服务器配置</el-button>
            <span v-if="restartInfo" style="font-size: 12px; color: var(--text-muted);">
              托管方式:
              <el-tag size="small" :type="restartInfo.self_restart ? 'warning' : 'success'">
                {{ restartSupervisorLabel }}
              </el-tag>
              <span v-if="restartInfo.overridden" style="margin-left: 6px;">(配置 override)</span>
            </span>
          </div>
          <div
            v-if="restartInfo && restartInfo.self_restart"
            style="margin-top: 8px; font-size: 12px; color: var(--el-color-warning);"
          >
            未检测到外部进程守护,重启将通过 helper 脚本自托管完成。若失败请手动在服务器上重新启动服务。
          </div>
        </UiCard>
      </el-col>

      <el-col :xs="24" :md="12">
        <UiCard title="学生端配置说明">

          <div class="config-guide">
            <p>在学生端的 <code>client_config.yaml</code> 文件中配置：</p>
            <pre>server:
  url: "{{ wsScheme }}://{{ serverHost }}:{{ serverPort }}/ws/client"
  secret_key: "{{ secretKeyVisible ? (secretKey || '(未配置)') : '••••••••' }}"</pre>
            <div style="margin-top: 10px; display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
              <el-input
                :model-value="secretKey || ''"
                :type="secretKeyVisible ? 'text' : 'password'"
                readonly
                style="width: 100%; max-width: 260px; font-family: monospace;"
                placeholder="(未配置)"
              />
              <el-button @click="secretKeyVisible = !secretKeyVisible">
                {{ secretKeyVisible ? '隐藏' : '显示' }}
              </el-button>
              <el-button :disabled="!secretKey" @click="copySecretKey">
                复制
              </el-button>
            </div>
          </div>
        </UiCard>
      </el-col>
    </el-row>

    <UiCard v-if="authStore.isAdmin" id="section-deployment" title="部署模式与局域网发现" style="margin-top: 20px">

      <el-skeleton v-if="deploymentLoading" :rows="2" animated />

      <template v-else-if="deployment">
        <el-descriptions :column="1" border>
          <el-descriptions-item label="部署模式">
            <el-select
              v-model="deploymentForm.mode"
              style="width: 160px"
              @change="deploymentDirty = true"
            >
              <el-option label="自动判定 (auto)" value="auto" />
              <el-option label="本地教师端 (local)" value="local" />
              <el-option label="远程服务器 (remote)" value="remote" />
            </el-select>
          </el-descriptions-item>
          <el-descriptions-item label="自定义发现端口">
            <el-input-number
              v-model="deploymentForm.discovery_port"
              :min="1024"
              :max="65535"
              style="width: 160px"
              @change="deploymentDirty = true"
            />
          </el-descriptions-item>
          <el-descriptions-item label="UDP 发现状态">
            <el-tag :type="deployment.discovery_active ? 'success' : 'info'" size="small">
              {{ deployment.discovery_active ? '已启用' : '未启用' }}
            </el-tag>
            <span v-if="deployment.mode === 'auto'" style="margin-left: 8px; color: var(--text-muted); font-size: 12px">
              (auto 模式判定: {{ deployment.discovery_should_enable ? '应启用' : '不启用' }})
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="当前连接地址">
            <el-tag :type="serverHostIsPrivate ? 'success' : 'warning'" size="small">
              {{ serverHost }}
            </el-tag>
            <span style="margin-left: 8px; color: var(--text-muted); font-size: 12px">
              {{ serverHostIsPrivate ? '局域网私网地址，学生端可自动发现' : '公网/非私网地址，请手动设置模式为"远程服务器"' }}
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="服务器网卡 IP">
            <el-tag
              v-for="ip in deployment.local_ips"
              :key="ip"
              size="small"
              type="info"
              style="margin-right: 6px"
            >
              {{ ip }}
            </el-tag>
            <div
              v-if="deployment?.local_ips?.some(ip => deployment?.private_ips?.includes(ip)) && !serverHostIsPrivate"
              style="margin-top: 4px; color: var(--el-color-warning); font-size: 12px"
            >
              注意：服务器网卡显示私网 IP（可能是云服务商 VPC 内网），与实际访问地址不符，auto 模式会误判，请手动选择"远程服务器"。
            </div>
          </el-descriptions-item>
        </el-descriptions>

        <div style="margin-top: 12px">
          <el-button
            type="primary"
            :loading="deploymentSaving"
            :disabled="!deploymentDirty"
            @click="handleDeploymentSave"
          >
            保存并应用
          </el-button>
        </div>

        <FirewallSettings :result="firewallResult" :disabled="deploymentSaving" />

        <el-alert
          type="info"
          :closable="false"
          show-icon
          style="margin-top: 8px"
        >
          <template #title>
            <span v-if="deployment.mode === 'local' || (deployment.mode === 'auto' && serverHostIsPrivate)">
              学生端客户端会通过 UDP 广播自动发现服务器（{{ serverHost }}），无需手动配置 IP。
            </span>
            <span v-else>
              远程模式下 UDP 发现已禁用，学生端需在配置文件中填写服务器地址：{{ serverHost }}。
            </span>
          </template>
        </el-alert>
      </template>
    </UiCard>

    <UiCard v-if="authStore.isAdmin" id="section-file-transfer" title="文件传输大小限制" style="margin-top: 20px">

      <el-skeleton v-if="ftLoading" :rows="2" animated />

      <template v-else>
        <el-descriptions :column="1" border>
          <el-descriptions-item label="提交默认单文件上限">
            <el-input-number v-model="ftForm.submissionMb" :min="0" :max="102400" :step="10" @change="ftDirty = true" />
            <span style="margin-left: 8px; color: var(--text-secondary)">MB（0 = 不限制）</span>
          </el-descriptions-item>
          <el-descriptions-item label="下发文件单文件上限">
            <el-input-number v-model="ftForm.outgoingMb" :min="0" :max="102400" :step="10" @change="ftDirty = true" />
            <span style="margin-left: 8px; color: var(--text-secondary)">MB（0 = 不限制）</span>
          </el-descriptions-item>
        </el-descriptions>

        <div style="margin-top: 12px">
          <el-button type="primary" :loading="ftSaving" :disabled="!ftDirty" @click="handleFtSave">保存</el-button>
        </div>

        <el-alert type="info" :closable="false" show-icon style="margin-top: 8px">
          <template #title>
            「发起提交」时可对单个会话单独设置上限；此处是会话留空（0）时使用的全局默认值。修改后立即生效，无需重启服务。
          </template>
        </el-alert>
      </template>
    </UiCard>

    <UiCard v-if="authStore.isAdmin" id="section-device-display" title="设备名称显示" style="margin-top: 20px">

      <el-skeleton v-if="ddLoading" :rows="3" animated />

      <template v-else>
        <el-form
          :label-position="isMobile ? 'top' : 'right'"
          :label-width="isMobile ? 'auto' : '110px'"
        >
          <el-form-item label="设备 ID 显示">
            <el-radio-group v-model="ddForm.mode" @change="ddDirty = true">
              <el-radio value="full">完整</el-radio>
              <el-radio value="short">部分（前 N 位）</el-radio>
              <el-radio value="hidden">不显示</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="ddForm.mode === 'short'" label="显示位数">
            <el-input-number v-model="ddForm.shortLen" :min="1" :max="16" :step="1" @change="ddDirty = true" />
            <span style="margin-left: 8px; color: var(--text-secondary)">位（1-16）</span>
          </el-form-item>
          <el-form-item label="预览">
            <div class="dd-preview">
              <div>普通设备：<code>{{ ddPreview.normal }}</code></div>
              <div>签到设备：<code>{{ ddPreview.bound }}</code></div>
            </div>
          </el-form-item>
        </el-form>

        <div style="margin-top: 4px">
          <el-button type="primary" :loading="ddSaving" :disabled="!ddDirty" @click="handleDdSave">保存</el-button>
        </div>

        <el-alert type="info" :closable="false" show-icon style="margin-top: 8px">
          <template #title>
            计算机名与签到学生姓名始终显示；此项只控制设备 ID 部分。修改后所有管理员/老师的 WebUI 设备标签即时生效，无需重启。
          </template>
        </el-alert>
      </template>
    </UiCard>

    <UiCard v-if="authStore.isAdmin" id="section-p2p-relay" title="P2P 中继分流（文件分发加速）" style="margin-top: 20px">

      <el-skeleton v-if="p2pLoading" :rows="3" animated />

      <template v-else>
        <el-descriptions :column="1" border>
          <el-descriptions-item label="启用 P2P 中继">
            <el-switch v-model="p2pForm.enabled" @change="p2pDirty = true" />
            <span style="margin-left: 10px; color: var(--text-secondary)">
              分发大文件时，服务端先发给少数几台学生机，其余从就近的它们拉取，降低服务器出口带宽
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="启用阈值">
            <el-input-number v-model="p2pForm.minTargets" :min="2" :max="1000" :step="1" @change="p2pDirty = true" />
            <span style="margin-left: 8px; color: var(--text-secondary)">目标设备 ≥ 此值才启用中继</span>
          </el-descriptions-item>
          <el-descriptions-item label="每网段中继数">
            <el-input-number v-model="p2pForm.relayCount" :min="1" :max="32" :step="1" @change="p2pDirty = true" />
            <span style="margin-left: 8px; color: var(--text-secondary)">充当临时服务器的台数</span>
          </el-descriptions-item>
          <el-descriptions-item label="中继端口">
            <el-input-number v-model="p2pForm.relayPort" :min="1024" :max="65535" :step="1" @change="p2pDirty = true" />
            <span style="margin-left: 8px; color: var(--text-secondary)">客户端对外提供文件的 TCP 端口</span>
          </el-descriptions-item>
          <el-descriptions-item label="说明文字">
            <el-input
              v-model="p2pForm.description"
              type="textarea"
              :rows="2"
              maxlength="256"
              show-word-limit
              @input="p2pDirty = true"
            />
          </el-descriptions-item>
        </el-descriptions>

        <div style="margin-top: 12px">
          <el-button type="primary" :loading="p2pSaving" :disabled="!p2pDirty" @click="handleP2pSave">保存</el-button>
          <el-button :loading="p2pTesting" @click="handleP2pSelftest">连通性自检</el-button>
        </div>

        <el-alert type="warning" :closable="false" show-icon style="margin-top: 8px">
          <template #title>
            适用于有线局域网机房；单个 WiFi 热点下不要开启 —— 无线是共享介质，中继反而占用双倍空口带宽。开启前建议先「连通性自检」确认客户端互连未被防火墙 / NetGuard 拦截。
          </template>
        </el-alert>

        <el-alert
          v-if="p2pTestResult"
          :type="p2pTestResult.reachable ? 'success' : 'error'"
          :closable="true"
          show-icon
          style="margin-top: 8px"
          @close="p2pTestResult = null"
        >
          <template #title>
            <template v-if="p2pTestResult.reachable">
              客户端互连正常（{{ p2pTestResult.device_a?.name }} ↔ {{ p2pTestResult.device_b?.name }}，端口 {{ p2pTestResult.port }}，延迟 {{ p2pTestResult.latency_ms }} ms）
            </template>
            <template v-else>
              {{ p2pTestResult.error || '自检失败' }}
            </template>
          </template>
        </el-alert>
      </template>
    </UiCard>

    <UiCard v-if="authStore.isAdmin" id="section-ssl" title="HTTPS 证书管理" style="margin-top: 20px">

      <el-skeleton v-if="sslLoading" :rows="2" animated />

      <template v-else>
        <el-alert
          v-if="sslStatus && sslStatus.enabled"
          type="success"
          :closable="false"
          show-icon
          title="HTTPS 已启用"
          description="当前服务器已配置 SSL 证书。"
          style="margin-bottom: 12px"
        />
        <el-alert
          v-else
          type="info"
          :closable="false"
          show-icon
          title="HTTPS 未启用"
          description="上传 SSL 证书和私钥以启用 HTTPS 加密连接。"
          style="margin-bottom: 12px"
        />

        <!-- 证书解析失败提示 -->
        <el-alert
          v-if="sslStatus && sslStatus.enabled && !sslStatus.cert_info && sslStatus.cert_parse_error"
          type="warning"
          :closable="false"
          show-icon
          title="证书信息解析失败"
          :description="sslStatus.cert_parse_error"
          style="margin-bottom: 12px"
        />

        <!-- 当前证书信息 -->
        <el-descriptions
          v-if="sslStatus && sslStatus.enabled && sslStatus.cert_info && sslStatus.cert_info.not_after"
          :column="1"
          border
          style="margin-bottom: 16px"
        >
          <el-descriptions-item label="域名">
            {{ sslStatus.cert_info.subject_cn || '-' }}
            <template v-if="sslStatus.cert_info.san_dns && sslStatus.cert_info.san_dns.length > 1">
              <el-tag
                v-for="san in sslStatus.cert_info.san_dns.slice(1)"
                :key="san"
                size="small"
                style="margin-left: 4px"
              >{{ san }}</el-tag>
            </template>
          </el-descriptions-item>
          <el-descriptions-item label="颁发者">
            {{ sslStatus.cert_info.issuer_org || sslStatus.cert_info.issuer_cn || '-' }}
          </el-descriptions-item>
          <el-descriptions-item label="生效时间">
            {{ formatDate(sslStatus.cert_info.not_before) || '-' }}
          </el-descriptions-item>
          <el-descriptions-item label="到期时间">
            <span>{{ formatDate(sslStatus.cert_info.not_after) || '-' }}</span>
            <el-tag
              v-if="sslCertExpired"
              type="danger"
              size="small"
              style="margin-left: 8px"
            >已过期</el-tag>
            <el-tag
              v-else-if="sslCertDaysLeft !== null && sslCertDaysLeft <= 30"
              type="warning"
              size="small"
              style="margin-left: 8px"
            >剩余 {{ sslCertDaysLeft }} 天</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="证书路径">
            <code style="font-size: 12px">{{ sslStatus.certfile }}</code>
          </el-descriptions-item>
        </el-descriptions>

        <!-- 输入模式选择 -->
        <el-radio-group
          v-model="sslInputMode"
          style="margin-bottom: 16px"
          @change="onSslInputModeChange"
        >
          <el-radio-button value="upload">文件上传</el-radio-button>
          <el-radio-button value="text">文本粘贴</el-radio-button>
          <el-radio-button value="renew" :disabled="!sslStatus?.enabled">
            续签证书
          </el-radio-button>
        </el-radio-group>

        <!-- 文件上传模式 -->
        <el-form
          v-if="sslInputMode === 'upload'"
          :label-position="isMobile ? 'top' : 'right'"
          :label-width="isMobile ? 'auto' : '100px'"
          style="max-width: 520px"
        >
          <el-form-item label="证书文件">
            <el-upload
              ref="certUploadRef"
              :auto-upload="false"
              :limit="1"
              :on-change="(f: any) => sslCertFile = f.raw"
              :on-remove="() => sslCertFile = null"
              accept=".pem,.crt,.cer"
            >
              <el-button type="primary" plain>选择证书 (.pem/.crt)</el-button>
            </el-upload>
          </el-form-item>
          <el-form-item label="私钥文件">
            <el-upload
              ref="keyUploadRef"
              :auto-upload="false"
              :limit="1"
              :on-change="(f: any) => sslKeyFile = f.raw"
              :on-remove="() => sslKeyFile = null"
              accept=".pem,.key"
            >
              <el-button type="primary" plain>选择私钥 (.pem/.key)</el-button>
            </el-upload>
          </el-form-item>
          <el-form-item>
            <el-button
              type="primary"
              :loading="sslUploading"
              :disabled="!sslCertFile || !sslKeyFile"
              @click="handleSslUpload"
            >
              上传并验证
            </el-button>
          </el-form-item>
        </el-form>

        <!-- 文本粘贴模式 -->
        <el-form
          v-else-if="sslInputMode === 'text'"
          :label-position="isMobile ? 'top' : 'right'"
          :label-width="isMobile ? 'auto' : '100px'"
          style="max-width: 720px"
        >
          <el-skeleton v-if="sslTextLoading" :rows="4" animated />
          <template v-else>
            <el-form-item label="证书 (PEM)">
              <el-input
                v-model="sslCertText"
                type="textarea"
                :rows="8"
                placeholder="-----BEGIN CERTIFICATE-----&#10;...&#10;-----END CERTIFICATE-----"
                spellcheck="false"
                style="font-family: monospace; font-size: 12px"
              />
            </el-form-item>
            <el-form-item label="私钥 (PEM)">
              <el-input
                v-model="sslKeyText"
                type="textarea"
                :rows="8"
                placeholder="粘贴 PEM 格式私钥内容"
                spellcheck="false"
                style="font-family: monospace; font-size: 12px"
              />
            </el-form-item>
            <el-form-item>
              <el-button
                type="primary"
                :loading="sslTextSaving"
                :disabled="!sslCertText.trim() || !sslKeyText.trim()"
                @click="handleSslSaveText"
              >
                保存并验证
              </el-button>
            </el-form-item>
          </template>
        </el-form>

        <!-- 续签证书模式 -->
        <template v-else-if="sslInputMode === 'renew'">
          <el-alert
            type="info"
            :closable="false"
            show-icon
            style="margin-bottom: 12px"
          >
            <template #title>
              续签证书时私钥不变，只需提供新的证书文件即可。
            </template>
          </el-alert>
          <el-radio-group v-model="sslRenewMode" size="small" style="margin-bottom: 12px">
            <el-radio-button value="text">粘贴文本</el-radio-button>
            <el-radio-button value="upload">上传文件</el-radio-button>
          </el-radio-group>
          <el-form
            :label-position="isMobile ? 'top' : 'right'"
            :label-width="isMobile ? 'auto' : '100px'"
            style="max-width: 720px"
          >
            <el-form-item v-if="sslRenewMode === 'upload'" label="新证书文件">
              <el-upload
                ref="renewCertUploadRef"
                :auto-upload="false"
                :limit="1"
                :on-change="(f: any) => sslRenewCertFile = f.raw"
                :on-remove="() => sslRenewCertFile = null"
                accept=".pem,.crt,.cer"
              >
                <el-button type="primary" plain>选择证书 (.pem/.crt)</el-button>
              </el-upload>
            </el-form-item>
            <el-form-item v-else label="新证书 (PEM)">
              <el-input
                v-model="sslRenewCertText"
                type="textarea"
                :rows="8"
                placeholder="-----BEGIN CERTIFICATE-----&#10;...&#10;-----END CERTIFICATE-----"
                spellcheck="false"
                style="font-family: monospace; font-size: 12px"
              />
            </el-form-item>
            <el-form-item>
              <el-button
                type="primary"
                :loading="sslRenewing"
                :disabled="sslRenewMode === 'upload' ? !sslRenewCertFile : !sslRenewCertText.trim()"
                @click="handleSslRenew"
              >
                续签并验证
              </el-button>
            </el-form-item>
          </el-form>
        </template>

        <!-- 禁用按钮 -->
        <div v-if="sslStatus && sslStatus.enabled" style="margin-top: 8px">
          <el-button
            type="danger"
            plain
            :loading="sslDisabling"
            @click="handleSslDisable"
          >
            禁用 HTTPS
          </el-button>
        </div>

        <el-alert
          v-if="sslStatus && sslStatus.enabled && sslStatus.hot_reload"
          type="success"
          :closable="false"
          show-icon
          style="margin-top: 8px"
        >
          <template #title>证书热重载已启用：上传/续签证书后几分钟内自动生效，无需重启服务</template>
        </el-alert>
        <el-alert
          v-else
          type="warning"
          :closable="false"
          show-icon
          style="margin-top: 8px"
        >
          <template #title>修改证书配置后需要重启服务才能生效</template>
        </el-alert>
      </template>
    </UiCard>

    <UiCard id="section-about" title="关于拟端电子教室（社区版）" style="margin-top: 20px">
      <el-descriptions :column="1" border>
        <el-descriptions-item label="产品版本">
          <div class="about-brand-row">
            <BrandLogo :size="24" />
            <span class="about-brand-name">拟端电子教室（社区版）</span>
            <el-tag type="success" size="small">AGPL-3.0 开源</el-tag>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="运行模式">
          免授权文件直接启动 · 支持预编译 Windows 原生媒体 / 网络 / 传输加速组件
        </el-descriptions-item>
        <el-descriptions-item label="官方网站与开源地址">
          <div class="about-links">
            <a
              href="https://niduan.org"
              target="_blank"
              rel="noopener noreferrer"
              class="about-link-btn"
            >
              官方网站（niduan.org）
            </a>
            <a
              href="https://github.com/dev44c/niduan-classroom"
              target="_blank"
              rel="noopener noreferrer"
              class="about-link-btn"
            >
              开源仓库（GitHub）
            </a>
            <a
              href="https://github.com/dev44c/niduan-classroom/releases"
              target="_blank"
              rel="noopener noreferrer"
              class="about-link-btn"
            >
              版本发布与下载
            </a>
            <a
              href="https://niduan.org/contact"
              target="_blank"
              rel="noopener noreferrer"
              class="about-link-btn"
            >
              商业版升级与演示预约
            </a>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="已启用核心能力">
          <div class="feature-tags">
            <el-tag
              v-for="f in licenseStore.features"
              :key="f"
              size="small"
              type="info"
              style="margin-right: 6px; margin-bottom: 4px"
            >
              {{ f }}
            </el-tag>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="商业授权与平滑升级">
          如需闭源商业许可或教学增长版 / 智慧校园版扩展能力（人工智能助教与学伴、题库机考与人脸监考、课后作业门户、积分商城与虚拟宠物、多教师分权管理、机房批量装机等），请访问官方网站或参阅项目根目录 <code>COMMERCIAL-LICENSE.md</code>。
        </el-descriptions-item>
      </el-descriptions>
    </UiCard>

    <UiCard id="section-manual" title="使用手册" style="margin-top: 20px">
      <div class="manual-card-body">
        <p class="manual-card-desc">
          包含服务端部署配置、课堂签到与互动、屏幕监控与广播、白板协同、网络 / 应用 / 文件管控及数据备份等操作说明，支持在新窗口浏览或打印 / 导出 PDF。
        </p>
        <div class="manual-card-actions">
          <el-button
            type="primary"
            :icon="ReadingIcon"
            :disabled="!manualAvailable"
            @click="openTeacherManual"
          >
            在新窗口打开使用手册
          </el-button>
          <span v-if="!manualLoading && !manualAvailable" class="manual-card-hint">
            当前部署未内置使用手册文件
          </span>
        </div>
      </div>
    </UiCard>

    <UiCard v-if="authStore.isAdmin" id="section-startup" title="启动自检" style="margin-top: 20px">

      <el-skeleton v-if="startupLoading" :rows="3" animated />

      <template v-else>
        <el-alert
          v-if="startupCheck && startupCheck.healthy"
          type="success"
          :closable="false"
          show-icon
          title="启动自检通过"
          description="配置校验、目录权限和数据库迁移状态正常。"
        />
        <el-alert
          v-else-if="startupCheck"
          type="error"
          :closable="false"
          show-icon
          :title="`启动自检发现 ${startupCheck.errors.length} 个错误`"
          description="请根据下方错误定位信息修复配置或系统权限问题。"
        />
        <el-alert
          v-else
          type="warning"
          :closable="false"
          show-icon
          title="未获取到启动自检结果"
          description="请检查服务端日志或刷新页面重试。"
        />

        <el-descriptions v-if="startupCheck" :column="1" border style="margin-top: 12px">
          <el-descriptions-item label="检查时间">
            {{ startupCheck.checked_at }}
          </el-descriptions-item>
          <el-descriptions-item label="严格模式">
            {{ startupCheck.strict ? '开启' : '关闭' }}
          </el-descriptions-item>
          <el-descriptions-item label="数据库版本">
            <div class="migration-list">
              <div v-for="item in startupCheck.migrations" :key="item.db_name">
                {{ item.db_name }}: v{{ item.current_version }} / target v{{ item.target_version }}
              </div>
            </div>
          </el-descriptions-item>
        </el-descriptions>

        <div
          v-if="startupCheck && (startupCheck.errors.length || startupCheck.warnings.length)"
          class="startup-issues"
        >
          <div
            v-for="issue in startupIssues"
            :key="`${issue.code}-${issue.location}`"
            class="issue-item"
          >
            <div class="issue-main">
              <code class="issue-code">{{ issue.code }}</code>
              <span>{{ issue.message }}</span>
            </div>
            <div v-if="issue.hint" class="issue-hint">建议：{{ issue.hint }}</div>
            <div class="issue-location">位置：{{ issue.location }}</div>
          </div>
        </div>
      </template>
    </UiCard>

    <UiCard id="section-password" title="修改密码" style="margin-top: 20px">

      <el-alert
        v-if="authStore.mustChangePassword"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
        title="当前账号需要修改密码"
        description="检测到你正在使用默认密码或管理员要求你修改密码。修改成功后，旧密码将失效。"
      />

      <el-form
        ref="passwordFormRef"
        :model="passwordForm"
        :rules="passwordRules"
        :label-position="isMobile ? 'top' : 'right'"
        :label-width="isMobile ? 'auto' : '100px'"
        style="max-width: 420px"
      >
        <el-form-item label="当前密码" prop="current">
          <el-input v-model="passwordForm.current" type="password" show-password />
        </el-form-item>
        <el-form-item label="新密码" prop="newPassword">
          <el-input v-model="passwordForm.newPassword" type="password" show-password />
        </el-form-item>
        <el-form-item label="确认密码" prop="confirm">
          <el-input v-model="passwordForm.confirm" type="password" show-password />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="savingPassword" @click="changePassword">
            修改密码
          </el-button>
        </el-form-item>
      </el-form>
    </UiCard>

    <!-- 重启进度弹窗 (不可关闭/不可点遮罩,直到完成或最终失败) -->
    <el-dialog
      v-model="restartDialogVisible"
      :title="restartPhase === 'failed' ? '重启失败' : '正在重启服务器'"
      :width="isMobile ? '94%' : '480px'"
      :show-close="restartPhase === 'failed'"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      append-to-body
      align-center
    >
      <div v-if="restartPhase !== 'failed'" style="text-align: center; padding: 8px 0;">
        <el-progress
          type="circle"
          :percentage="restartProgressPct"
          :status="restartPhase === 'done' ? 'success' : undefined"
          :width="100"
        />
        <div style="margin-top: 16px; color: var(--text-muted);">
          {{ restartProgressMessage }}
        </div>
        <div style="margin-top: 6px; font-size: 12px; color: var(--text-muted);">
          所有学生客户端将自动重连,无需在每台机器上操作。
        </div>
      </div>

      <div v-else style="padding: 4px 0;">
        <el-alert
          type="error"
          :closable="false"
          show-icon
          title="超时未检测到服务器恢复"
          :description="restartFailureMessage"
          style="margin-bottom: 12px;"
        />
        <div style="font-size: 13px; line-height: 1.7;">
          可能的原因:
          <ul style="margin: 6px 0 0 20px; padding: 0;">
            <li>服务器进程退出后未被 supervisor 拉起 (例如 cmd 直接启动 / schtasks)</li>
            <li>新进程端口冲突 / 启动报错 — 请查看服务端日志</li>
            <li>网络中断,前端无法访问服务器</li>
          </ul>
        </div>

        <!-- systemd 专属排查指引 -->
        <el-alert
          v-if="restartInfo?.supervised_by_effective === 'systemd'"
          type="warning"
          :closable="false"
          show-icon
          style="margin-top: 12px;"
        >
          <template #title>systemd 托管 — 请检查 unit 的 Restart 设置</template>
          <div style="font-size: 12px; line-height: 1.7;">
            常见原因: unit 文件没配 <code>Restart=on-failure</code> 或 <code>Restart=always</code>。
            <br />
            排查命令(在服务器 SSH 里执行):
            <pre style="background: var(--el-fill-color-light); padding: 8px; margin: 6px 0; border-radius: 4px; font-size: 12px;">systemctl show &lt;your-service&gt;.service -p Restart -p RestartSec
journalctl -u &lt;your-service&gt;.service -n 80 --no-pager</pre>
            如果 <code>Restart=no</code>,请编辑 unit 文件加上 <code>Restart=on-failure</code>,然后:
            <pre style="background: var(--el-fill-color-light); padding: 8px; margin: 6px 0; border-radius: 4px; font-size: 12px;">sudo systemctl daemon-reload
sudo systemctl restart &lt;your-service&gt;.service</pre>
          </div>
        </el-alert>

        <!-- docker 排查指引 -->
        <el-alert
          v-else-if="restartInfo?.supervised_by_effective === 'docker'"
          type="warning"
          :closable="false"
          show-icon
          style="margin-top: 12px;"
        >
          <template #title>Docker 容器 — 请检查 --restart 策略</template>
          <div style="font-size: 12px; line-height: 1.7;">
            容器启动时需带 <code>--restart=unless-stopped</code> 或 <code>--restart=on-failure</code>,
            否则进程退出后容器会停止。检查命令:
            <pre v-pre style="background: var(--el-fill-color-light); padding: 8px; margin: 6px 0; border-radius: 4px; font-size: 12px;">docker inspect &lt;container&gt; --format='{{.HostConfig.RestartPolicy.Name}}'</pre>
          </div>
        </el-alert>

        <el-descriptions :column="1" border style="margin-top: 12px;" size="small">
          <el-descriptions-item label="服务端日志路径">
            <code style="font-size: 12px;">{server data_dir}/logs/server-all.log</code>
            <br />
            <span style="font-size: 12px; color: var(--text-muted);">
              通常位于项目根目录的 <code>./data/logs/</code> 或 <code>C:\ProgramData\ClassroomControl\server\logs\</code>
            </span>
          </el-descriptions-item>
          <el-descriptions-item v-if="restartInfo" label="本次重启方式">
            {{ restartSupervisorLabel }} — {{ restartInfo.hint }}
          </el-descriptions-item>
        </el-descriptions>
      </div>

      <template #footer>
        <template v-if="restartPhase === 'done'">
          <el-button type="primary" @click="reloadPage">刷新页面</el-button>
        </template>
        <template v-else-if="restartPhase === 'failed'">
          <el-button @click="retryProbe">重新检测</el-button>
          <el-button type="primary" @click="reloadPage">手动刷新页面</el-button>
        </template>
        <template v-else>
          <span style="font-size: 12px; color: var(--text-muted);">
            请勿关闭浏览器,完成后会自动刷新...
          </span>
        </template>
      </template>
    </el-dialog>

    <ServerConfigDialog v-model:visible="serverConfigVisible" />
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'Settings' })
import { ref, reactive, computed, onMounted, onBeforeUnmount } from 'vue'
import { UiPageHeader, UiCard } from '@/components/ui'
import { useDevicesStore } from '@/stores/devices'
import { useAuthStore } from '@/stores/auth'
import { useLicenseStore } from '@/stores/license'
import BrandLogo from '@/components/common/BrandLogo.vue'
import { changePassword as apiChangePassword } from '@/api/auth'
import {
  getServerInfo,
  getStartupCheck,
  getDeployment,
  setDeployment,
  getFileTransferSettings,
  setFileTransferSettings,
  getDeviceDisplay,
  setDeviceDisplay,
  type DeviceIdMode,
  getP2pRelaySettings,
  setP2pRelaySettings,
  runP2pRelaySelftest,
  type P2pRelaySelftestResponse,
  getSslStatus,
  uploadSslCert,
  disableSsl,
  getSslCertText,
  saveSslText,
  renewSslCert,
  getRestartInfo,
  restartServer,
  getRestartStatus,
  type StartupCheckResponse,
  type StartupIssue,
  type SslStatusResponse,
  type DeploymentResponse,
  type RestartInfoResponse,
  getManualStatus,
  type ManualStatusResponse,
} from '@/api/system'
import { setDeviceIdDisplay } from '@/api/devices'
import { Refresh as RefreshIcon, Setting as SettingIcon, Reading as ReadingIcon } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { extractApiErrorMessage, isApiErrorNotified } from '@/api/error'
import { useIsMobile } from '@/utils/responsive'
import ServerConfigDialog from '@/components/system/ServerConfigDialog.vue'
import FirewallSettings from '@/components/settings/FirewallSettings.vue'
import type { FirewallStatus } from '@/api/system'

const isMobile = useIsMobile(900)
const devicesStore = useDevicesStore()
const authStore = useAuthStore()
const licenseStore = useLicenseStore()

// 目录导航
const tocItems = computed(() => {
  if (!authStore.isAdmin) {
    return [
      { id: 'section-about', label: '关于社区版' },
      { id: 'section-manual', label: '使用手册' },
      { id: 'section-password', label: '修改密码' },
    ]
  }
  return [
    { id: 'section-server', label: '服务器信息' },
    { id: 'section-deployment', label: '部署模式' },
    { id: 'section-file-transfer', label: '文件传输' },
    { id: 'section-device-display', label: '设备名称显示' },
    { id: 'section-p2p-relay', label: 'P2P 中继' },
    { id: 'section-ssl', label: 'HTTPS 证书' },
    { id: 'section-about', label: '关于社区版' },
    { id: 'section-manual', label: '使用手册' },
    { id: 'section-startup', label: '启动自检' },
    { id: 'section-password', label: '修改密码' },
  ]
})
const activeSection = ref(authStore.isAdmin ? 'section-server' : 'section-password')
let tocObserver: IntersectionObserver | null = null

const manualLoading = ref(true)
const manualStatus = ref<ManualStatusResponse>({
  available: true,
  url: '/manual/teacher',
  title: '服务端 · 教师端管理手册',
})
const manualAvailable = computed(() => manualStatus.value.available)

async function loadManualStatus() {
  manualLoading.value = true
  try {
    manualStatus.value = await getManualStatus()
  } catch {
    manualStatus.value = { available: false, url: '/manual/teacher', title: '服务端 · 教师端管理手册' }
  } finally {
    manualLoading.value = false
  }
}

function openTeacherManual() {
  const target = manualStatus.value.url || '/manual/teacher'
  window.open(target, '_blank', 'noopener,noreferrer')
}

function scrollToSection(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

const serverHost = ref(window.location.hostname)
const serverPort = ref('8080')
const secretKeySet = ref(false)
const secretKey = ref('')
const secretKeyVisible = ref(false)
const wsScheme = ref<'ws' | 'wss'>('ws')
const startupLoading = ref(false)
const startupCheck = ref<StartupCheckResponse | null>(null)

// 服务器配置窗
const serverConfigVisible = ref(false)

// Deployment
const deploymentLoading = ref(false)
const deployment = ref<DeploymentResponse | null>(null)
const deploymentForm = reactive({ mode: 'auto', discovery_port: 8079 })
const deploymentDirty = ref(false)
const deploymentSaving = ref(false)
const firewallResult = ref<FirewallStatus | null>(null)

// 文件传输大小限制（全局默认）
const ftLoading = ref(false)
const ftSaving = ref(false)
const ftDirty = ref(false)
const ftForm = reactive({ submissionMb: 0, outgoingMb: 0 })

async function loadFileTransfer() {
  if (!authStore.isAdmin) return
  ftLoading.value = true
  try {
    const resp = await getFileTransferSettings()
    if (resp.ok) {
      ftForm.submissionMb = Math.round((resp.max_submission_file_bytes || 0) / (1024 * 1024))
      ftForm.outgoingMb = Math.round((resp.max_outgoing_file_bytes || 0) / (1024 * 1024))
      ftDirty.value = false
    }
  } catch (e) {
    // 静默：非关键设置
  } finally {
    ftLoading.value = false
  }
}

async function handleFtSave() {
  ftSaving.value = true
  try {
    const resp = await setFileTransferSettings({
      max_submission_file_bytes: Math.max(0, Math.round(ftForm.submissionMb * 1024 * 1024)),
      max_outgoing_file_bytes: Math.max(0, Math.round(ftForm.outgoingMb * 1024 * 1024)),
    })
    if (resp.ok) {
      ElMessage.success('已保存文件大小限制')
      ftDirty.value = false
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '保存失败')
  } finally {
    ftSaving.value = false
  }
}

// ── 设备名称显示（设备 id 展示策略，全局） ──
const ddLoading = ref(false)
const ddSaving = ref(false)
const ddDirty = ref(false)
const ddForm = reactive<{ mode: DeviceIdMode; shortLen: number }>({ mode: 'full', shortLen: 8 })

const ddPreview = computed(() => {
  const name = 'PC-LAB-07'
  const id = 'a3f9c2b1d4e5f607'
  const student = '张三'
  let idPart = ''
  if (ddForm.mode === 'full') idPart = id
  else if (ddForm.mode === 'short') idPart = id.slice(0, Math.max(1, Math.min(16, ddForm.shortLen)))
  const normal = idPart ? `${name}(${idPart})` : name
  const bound = idPart ? `${student}(${name}·${idPart})` : `${student}(${name})`
  return { normal, bound }
})

async function loadDeviceDisplay() {
  if (!authStore.isAdmin) return
  ddLoading.value = true
  try {
    const resp = await getDeviceDisplay()
    if (resp.ok) {
      ddForm.mode = resp.id_mode
      ddForm.shortLen = resp.id_short_len || 8
      ddDirty.value = false
    }
  } catch {
    // 静默：非关键设置
  } finally {
    ddLoading.value = false
  }
}

async function handleDdSave() {
  ddSaving.value = true
  try {
    const resp = await setDeviceDisplay({ id_mode: ddForm.mode, id_short_len: ddForm.shortLen })
    if (resp.ok) {
      // 立即应用到全站设备标签（无需刷新）
      setDeviceIdDisplay(resp.id_mode, resp.id_short_len)
      ddForm.mode = resp.id_mode
      ddForm.shortLen = resp.id_short_len
      ddDirty.value = false
      ElMessage.success('已保存设备名称显示设置')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '保存失败')
  } finally {
    ddSaving.value = false
  }
}

// P2P 中继分流（部署级开关）
const p2pLoading = ref(false)
const p2pSaving = ref(false)
const p2pTesting = ref(false)
const p2pDirty = ref(false)
const p2pForm = reactive({
  enabled: false,
  minTargets: 10,
  relayCount: 4,
  relayPort: 8770,
  description: '',
})
const p2pTestResult = ref<P2pRelaySelftestResponse | null>(null)

async function loadP2pRelay() {
  if (!authStore.isAdmin) return
  p2pLoading.value = true
  try {
    const resp = await getP2pRelaySettings()
    if (resp.ok) {
      p2pForm.enabled = resp.enabled
      p2pForm.minTargets = resp.config.min_targets
      p2pForm.relayCount = resp.config.relay_count
      p2pForm.relayPort = resp.config.relay_port
      p2pForm.description = resp.config.description || ''
      p2pDirty.value = false
    }
  } catch (e) {
    // 静默：非关键设置
  } finally {
    p2pLoading.value = false
  }
}

async function handleP2pSave() {
  p2pSaving.value = true
  try {
    const resp = await setP2pRelaySettings({
      enabled: p2pForm.enabled,
      config: {
        min_targets: p2pForm.minTargets,
        relay_count: p2pForm.relayCount,
        relay_port: p2pForm.relayPort,
        description: p2pForm.description,
      },
    })
    if (resp.ok) {
      ElMessage.success('已保存 P2P 中继设置')
      p2pDirty.value = false
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '保存失败')
  } finally {
    p2pSaving.value = false
  }
}

async function handleP2pSelftest() {
  p2pTesting.value = true
  p2pTestResult.value = null
  try {
    const resp = await runP2pRelaySelftest()
    p2pTestResult.value = resp
  } catch (e: any) {
    p2pTestResult.value = { ok: false, reachable: false, error: e?.response?.data?.detail || e?.message || '自检失败' }
  } finally {
    p2pTesting.value = false
  }
}

// 判断 serverHost 是否是局域网私网地址（用于 auto 模式提示）
const serverHostIsPrivate = computed(() => {
  const h = serverHost.value
  if (!h) return false
  const parts = h.split('.')
  if (parts.length !== 4) return false
  const a = parseInt(parts[0], 10)
  const b = parseInt(parts[1], 10)
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
})

// SSL
const sslLoading = ref(false)
const sslStatus = ref<SslStatusResponse | null>(null)
const sslCertFile = ref<File | null>(null)
const sslKeyFile = ref<File | null>(null)
const sslUploading = ref(false)
const sslDisabling = ref(false)
const certUploadRef = ref()
const keyUploadRef = ref()

// SSL text editing
const sslInputMode = ref<'upload' | 'text' | 'renew'>('upload')
const sslCertText = ref('')
const sslKeyText = ref('')
const sslTextSaving = ref(false)
const sslTextLoading = ref(false)
// SSL renew (cert only)
const sslRenewCertFile = ref<File | null>(null)
const sslRenewCertText = ref('')
const sslRenewMode = ref<'upload' | 'text'>('text')
const sslRenewing = ref(false)
const renewCertUploadRef = ref()

const onlineCount = computed(() => devicesStore.onlineCount)
const totalCount = computed(() => devicesStore.totalCount)
const startupIssues = computed<StartupIssue[]>(() => {
  if (!startupCheck.value) {
    return []
  }
  return [...startupCheck.value.errors, ...startupCheck.value.warnings]
})

const sslCertExpired = computed(() => {
  const exp = sslStatus.value?.cert_info?.not_after
  if (!exp) return false
  return new Date(exp) < new Date()
})

const sslCertDaysLeft = computed<number | null>(() => {
  const exp = sslStatus.value?.cert_info?.not_after
  if (!exp) return null
  const diff = new Date(exp).getTime() - Date.now()
  if (diff < 0) return 0
  return Math.ceil(diff / (1000 * 60 * 60 * 24))
})

function formatDate(iso?: string): string {
  if (!iso) return ''
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return iso
    return d.toLocaleString('zh-CN', {
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit'
    })
  } catch {
    return iso
  }
}

const passwordForm = reactive({
  current: '',
  newPassword: '',
  confirm: ''
})

const passwordFormRef = ref<FormInstance>()
const savingPassword = ref(false)

const passwordRules: FormRules = {
  current: [{ required: true, message: '请输入当前密码', trigger: 'blur' }],
  newPassword: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    { min: 8, message: '新密码长度不能少于 8 位', trigger: 'blur' },
    {
      validator: (_rule, value, callback) => {
        if (value && value === passwordForm.current) {
          callback(new Error('新密码不能与旧密码相同'))
          return
        }
        callback()
      },
      trigger: 'blur'
    }
  ],
  confirm: [
    { required: true, message: '请再次输入新密码', trigger: 'blur' },
    {
      validator: (_rule, value, callback) => {
        if (value !== passwordForm.newPassword) {
          callback(new Error('两次输入的密码不一致'))
          return
        }
        callback()
      },
      trigger: 'blur'
    }
  ]
}

onMounted(async () => {
  // 目录导航：IntersectionObserver 自动高亮当前可见区块
  const pageContent = document.querySelector('.page-content')
  tocObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          activeSection.value = entry.target.id
        }
      }
    },
    { root: pageContent, rootMargin: '-20% 0px -60% 0px', threshold: 0 },
  )
  for (const item of tocItems.value) {
    const el = document.getElementById(item.id)
    if (el) tocObserver.observe(el)
  }

  startupLoading.value = true
  sslLoading.value = true
  deploymentLoading.value = true
  try {
    await Promise.all([
      loadServerInfo(),
      loadStartupInfo(),
      loadSslStatus(),
      loadDeployment(),
      loadFileTransfer(),
      loadDeviceDisplay(),
      loadP2pRelay(),
      loadRestartInfo(),
      loadManualStatus(),
    ])
  } catch {
    secretKeySet.value = false
  } finally {
    startupLoading.value = false
    sslLoading.value = false
    deploymentLoading.value = false
  }
})

onBeforeUnmount(() => {
  tocObserver?.disconnect()
  tocObserver = null
  clearRestartTimers()
})

async function loadServerInfo() {
  try {
    const info = await getServerInfo()
    serverPort.value = String(info.port)
    secretKeySet.value = Boolean(info.secret_key_set)
    secretKey.value = info.secret_key ?? ''
    wsScheme.value = info.ws_scheme
  } catch {
    secretKeySet.value = false
  }
}

function copySecretKey() {
  if (!secretKey.value) return
  navigator.clipboard?.writeText(secretKey.value).then(() => {
    ElMessage.success('已复制')
  })
}

// ---------------------------------------------------------------------------
//  重启服务器
// ---------------------------------------------------------------------------

const restartInfo = ref<RestartInfoResponse | null>(null)
const restartButtonLoading = ref(false)
const restartDialogVisible = ref(false)
type RestartPhase = 'idle' | 'broadcasting' | 'waiting' | 'done' | 'failed'
const restartPhase = ref<RestartPhase>('idle')
const restartProgressPct = ref(0)
const restartProgressMessage = ref('')
const restartFailureMessage = ref('')
const restartOldInstanceId = ref('')
let restartPollTimer: number | null = null
let restartProgressTimer: number | null = null
let restartFailTimer: number | null = null
const RESTART_TOTAL_TIMEOUT_MS = 90_000

const SUPERVISOR_LABEL: Record<string, string> = {
  systemd: 'systemd 服务',
  nssm: 'NSSM 服务',
  scm: 'Windows 服务',
  schtasks: '任务计划',
  docker: 'Docker 容器',
  supervisord: 'supervisord',
  pm2: 'PM2',
  'bt-panel': '宝塔面板',
  none: '无守护 (自托管)',
}

const restartSupervisorLabel = computed(() => {
  if (!restartInfo.value) return '-'
  return (
    SUPERVISOR_LABEL[restartInfo.value.supervised_by_effective] ||
    restartInfo.value.supervised_by_effective ||
    '未知'
  )
})

async function loadRestartInfo() {
  try {
    restartInfo.value = await getRestartInfo()
  } catch {
    restartInfo.value = null
  }
}

function clearRestartTimers() {
  if (restartPollTimer !== null) {
    clearInterval(restartPollTimer)
    restartPollTimer = null
  }
  if (restartProgressTimer !== null) {
    clearInterval(restartProgressTimer)
    restartProgressTimer = null
  }
  if (restartFailTimer !== null) {
    clearTimeout(restartFailTimer)
    restartFailTimer = null
  }
}

async function onClickRestart() {
  const lines = [
    '确认要重启服务器吗?',
    '所有学生客户端将短暂断开并自动重连(约 10-15 秒)。',
  ]
  if (restartInfo.value?.self_restart) {
    lines.push('')
    lines.push('注意:当前未检测到外部进程守护,将通过 helper 脚本自托管重启。')
  }
  try {
    await ElMessageBox.confirm(lines.join('\n'), '重启服务器', {
      type: 'warning',
      confirmButtonText: '确认重启',
      cancelButtonText: '取消',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }

  restartButtonLoading.value = true
  try {
    const resp = await restartServer()
    restartOldInstanceId.value = resp.instance_id
    restartButtonLoading.value = false
    startRestartPolling(resp.eta_sec || 12)
  } catch (err: any) {
    restartButtonLoading.value = false
    if (!isApiErrorNotified(err)) {
      ElMessage.error(extractApiErrorMessage(err, '触发重启失败'))
    }
  }
}

function startRestartPolling(etaSec: number) {
  clearRestartTimers()
  restartPhase.value = 'broadcasting'
  restartProgressPct.value = 5
  restartProgressMessage.value = '正在通知客户端,服务器即将退出...'
  restartDialogVisible.value = true
  restartFailureMessage.value = ''

  const startedAt = Date.now()
  const expectedRestartMs = Math.max(etaSec * 1000, 8000)

  // 进度条平滑驱动
  restartProgressTimer = window.setInterval(() => {
    if (restartPhase.value === 'done' || restartPhase.value === 'failed') return
    const elapsed = Date.now() - startedAt
    if (elapsed < 3000) {
      restartProgressPct.value = Math.min(20, 5 + (elapsed / 3000) * 15)
      restartProgressMessage.value = '正在通知客户端,服务器即将退出...'
    } else if (elapsed < expectedRestartMs) {
      restartPhase.value = 'waiting'
      const phaseElapsed = elapsed - 3000
      const phaseTotal = Math.max(1, expectedRestartMs - 3000)
      restartProgressPct.value = 20 + Math.min(70, (phaseElapsed / phaseTotal) * 70)
      restartProgressMessage.value = '服务器进程退出中,正在重新启动...'
    } else {
      restartPhase.value = 'waiting'
      restartProgressPct.value = Math.min(95, 90 + ((elapsed - expectedRestartMs) / 30000) * 5)
      restartProgressMessage.value = '等待新进程启动并就绪...'
    }
  }, 200)

  // 探活轮询
  restartPollTimer = window.setInterval(async () => {
    if (restartPhase.value === 'done' || restartPhase.value === 'failed') return
    try {
      const st = await getRestartStatus()
      if (st && st.instance_id && st.instance_id !== restartOldInstanceId.value) {
        restartPhase.value = 'done'
        restartProgressPct.value = 100
        restartProgressMessage.value = '重启完成,即将刷新页面...'
        clearRestartTimers()
        window.setTimeout(() => reloadPage(), 1500)
      }
    } catch {
      // 探活失败视为"还在重启中",继续等待
    }
  }, 1500)

  // 总超时兜底
  restartFailTimer = window.setTimeout(() => {
    if (restartPhase.value !== 'done') {
      restartPhase.value = 'failed'
      restartFailureMessage.value = `超过 ${Math.round(RESTART_TOTAL_TIMEOUT_MS / 1000)} 秒未检测到服务器恢复,可能未能成功重启。`
      clearRestartTimers()
    }
  }, RESTART_TOTAL_TIMEOUT_MS)
}

function reloadPage() {
  clearRestartTimers()
  window.location.reload()
}

function retryProbe() {
  restartPhase.value = 'waiting'
  restartProgressPct.value = 80
  restartProgressMessage.value = '重新检测...'
  restartFailureMessage.value = ''
  // 给一次较短的探活窗口
  clearRestartTimers()
  const startedAt = Date.now()
  restartPollTimer = window.setInterval(async () => {
    if (restartPhase.value === 'done' || restartPhase.value === 'failed') return
    try {
      const st = await getRestartStatus()
      if (st && st.instance_id && st.instance_id !== restartOldInstanceId.value) {
        restartPhase.value = 'done'
        restartProgressPct.value = 100
        restartProgressMessage.value = '重启完成,即将刷新页面...'
        clearRestartTimers()
        window.setTimeout(() => reloadPage(), 1500)
      } else if (st && st.instance_id === restartOldInstanceId.value) {
        // 服务恢复了但 instance_id 没变 = 没有真重启 (例如只是 reload 配置)
        // 这里仍认为成功 - 至少服务器活着
        restartPhase.value = 'done'
        restartProgressPct.value = 100
        restartProgressMessage.value = '服务器已响应,即将刷新页面...'
        clearRestartTimers()
        window.setTimeout(() => reloadPage(), 1500)
      }
    } catch {
      // ignore
    }
    if (Date.now() - startedAt > 30_000) {
      restartPhase.value = 'failed'
      restartFailureMessage.value = '重新检测 30 秒仍无响应,服务器可能确实未恢复。'
      clearRestartTimers()
    }
  }, 1500)
}

async function loadStartupInfo() {
  try {
    startupCheck.value = await getStartupCheck()
  } catch {
    startupCheck.value = null
  }
}

async function loadSslStatus() {
  try {
    sslStatus.value = await getSslStatus()
  } catch {
    sslStatus.value = null
  }
}

async function loadDeployment() {
  try {
    const data = await getDeployment()
    deployment.value = data
    deploymentForm.mode = data.mode
    deploymentForm.discovery_port = data.discovery_port
    deploymentDirty.value = false
  } catch {
    deployment.value = null
  }
}

async function handleDeploymentSave() {
  deploymentSaving.value = true
  try {
    const result = await setDeployment({
      mode: deploymentForm.mode,
      discovery_port: deploymentForm.discovery_port,
    })
    firewallResult.value = result.firewall
    if (result.firewall.status === 'configured') {
      ElMessage.success('部署配置已保存，局域网防火墙规则已更新')
    } else {
      ElMessage.warning(`部署配置已保存；${result.firewall.message}`)
    }
    deploymentDirty.value = false
    await loadDeployment()
  } catch (e: any) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e) || '保存失败')
    }
  } finally {
    deploymentSaving.value = false
  }
}

async function handleSslUpload() {
  if (!sslCertFile.value || !sslKeyFile.value) return
  sslUploading.value = true
  try {
    const res = await uploadSslCert(sslCertFile.value, sslKeyFile.value)
    if (res.ok) {
      ElMessage.success(res.message)
      sslStatus.value = res.status
      // 清除上传组件
      sslCertFile.value = null
      sslKeyFile.value = null
      certUploadRef.value?.clearFiles()
      keyUploadRef.value?.clearFiles()
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '证书上传失败'))
    }
  } finally {
    sslUploading.value = false
  }
}

async function handleSslDisable() {
  try {
    await ElMessageBox.confirm(
      '禁用后需要重启服务才能回到 HTTP 模式，确定禁用 HTTPS？',
      '确认禁用',
      { confirmButtonText: '禁用', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return // 用户取消
  }
  sslDisabling.value = true
  try {
    const res = await disableSsl()
    if (res.ok) {
      ElMessage.success(res.message)
      await loadSslStatus()
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '禁用 HTTPS 失败'))
    }
  } finally {
    sslDisabling.value = false
  }
}

async function loadSslCertText() {
  sslTextLoading.value = true
  try {
    const res = await getSslCertText()
    sslCertText.value = res.cert_text
    sslKeyText.value = res.key_text
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '获取证书文本失败'))
    }
  } finally {
    sslTextLoading.value = false
  }
}

async function handleSslSaveText() {
  if (!sslCertText.value.trim() || !sslKeyText.value.trim()) return
  sslTextSaving.value = true
  try {
    const res = await saveSslText(sslCertText.value, sslKeyText.value)
    if (res.ok) {
      ElMessage.success(res.message)
      sslStatus.value = res.status
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '证书保存失败'))
    }
  } finally {
    sslTextSaving.value = false
  }
}

async function handleSslRenew() {
  const hasCert = sslRenewMode.value === 'upload'
    ? !!sslRenewCertFile.value
    : !!sslRenewCertText.value.trim()
  if (!hasCert) return
  sslRenewing.value = true
  try {
    const opts = sslRenewMode.value === 'upload'
      ? { certfile: sslRenewCertFile.value! }
      : { cert_text: sslRenewCertText.value }
    const res = await renewSslCert(opts)
    if (res.ok) {
      ElMessage.success(res.message)
      sslStatus.value = res.status
      sslRenewCertFile.value = null
      sslRenewCertText.value = ''
      renewCertUploadRef.value?.clearFiles()
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '证书续签失败'))
    }
  } finally {
    sslRenewing.value = false
  }
}

function onSslInputModeChange(mode: string) {
  if (mode === 'text' && !sslCertText.value && !sslKeyText.value) {
    loadSslCertText()
  }
}

async function changePassword() {
  const valid = await passwordFormRef.value?.validate().catch(() => false)
  if (!valid) return

  savingPassword.value = true
  try {
    const res = await apiChangePassword(
      passwordForm.current,
      passwordForm.newPassword,
      passwordForm.confirm
    )
    if (res.ok) {
      ElMessage.success(res.message || '密码修改成功')
      authStore.mustChangePassword = false
      passwordForm.current = ''
      passwordForm.newPassword = ''
      passwordForm.confirm = ''
      passwordFormRef.value?.clearValidate()
    } else {
      ElMessage.error('密码修改失败')
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '密码修改失败'))
    }
  } finally {
    savingPassword.value = false
  }
}
</script>

<style scoped lang="scss">
.config-guide {
  p {
    color: var(--ink-400);
    margin-bottom: 12px;
  }

  code {
    background: var(--surface-2);
    border: 1px solid var(--line);
    padding: 2px 6px;
    border-radius: 4px;
    color: var(--brand);
  }

  pre {
    background: var(--surface-2);
    border: 1px solid var(--line);
    padding: 16px;
    border-radius: 8px;
    overflow-x: auto;
    font-size: 13px;
    color: var(--ink-900);
  }
}

.feature-tags {
  display: flex;
  flex-wrap: wrap;
}

.about-brand-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.about-brand-name {
  font-weight: 600;
  color: var(--ink-900);
}

.about-links {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.about-link-btn {
  display: inline-flex;
  align-items: center;
  padding: 4px 12px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface-2);
  color: var(--accent);
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
  transition: border-color 0.2s, background-color 0.2s;

  &:hover {
    border-color: var(--accent);
    background: var(--surface);
  }
}

.license-overlay-note {
  margin-top: 8px;
}

.saas-sync-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.saas-sync-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.migration-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.stor-hint {
  width: 100%;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
  margin-top: 4px;
}

.startup-issues {
  margin-top: 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  overflow: hidden;
}

.branding-preview {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 14px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: 6px;
  min-width: 240px;
}

.branding-preview-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}

.branding-preview-label {
  color: var(--ink-400);
  font-size: 12px;
  min-width: 52px;
}

.branding-preview-title {
  font-weight: 600;
  color: var(--ink-900);
}

.issue-item {
  padding: 12px;
  border-top: 1px solid var(--line);
}

.issue-item:first-child {
  border-top: 0;
}

.issue-main {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.issue-code {
  background: var(--surface-2);
  border-radius: 4px;
  padding: 2px 6px;
}

.issue-hint {
  margin-top: 6px;
  color: var(--ink-500);
}

.issue-location {
  margin-top: 4px;
  color: var(--ink-400);
  font-size: 12px;
}

.manual-card-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.manual-card-desc {
  margin: 0;
  color: var(--ink-500);
  font-size: 13px;
  line-height: 1.65;
}

.manual-card-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.manual-card-hint {
  font-size: 12px;
  color: var(--ink-400);
}

.settings-toc {
  position: fixed;
  right: 24px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 10;
  display: flex;
  flex-direction: column;
  gap: 2px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 0;
  box-shadow: var(--e1);
}

.settings-toc-item {
  padding: 6px 16px;
  font-size: 13px;
  color: var(--ink-400);
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.2s, background 0.2s;
  border-left: 3px solid transparent;

  &:hover {
    color: var(--ink-900);
    background: var(--surface-2);
  }

  &.active {
    color: var(--brand);
    border-left-color: var(--brand);
    font-weight: 500;
  }
}

@media (max-width: 900px) {
  :deep(.el-descriptions) {
    .el-descriptions__label {
      width: auto;
      min-width: 80px;
    }
  }

  .config-guide pre {
    font-size: 11px;
    padding: 10px;
  }

  .settings-toc {
    display: none;
  }
}
</style>
