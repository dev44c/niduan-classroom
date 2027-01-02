<template>
  <el-dialog
    :model-value="modelValue"
    title="自动配置远程桌面 TURN 中继"
    width="780px"
    top="5vh"
    :close-on-click-modal="!running"
    :close-on-press-escape="!running"
    :show-close="!running"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-skeleton v-if="detecting" :rows="6" animated />

    <div v-else-if="detectError" class="turn-error-box">
      <el-alert type="error" :title="detectError" :closable="false" show-icon />
      <div style="margin-top: 12px">
        <el-button type="primary" @click="loadDetect">重新检测环境</el-button>
      </div>
    </div>

    <div v-else-if="env" class="turn-dialog-body">
      <!-- 环境与权限检测结果 -->
      <el-alert
        :type="env.can_auto_setup ? 'success' : 'warning'"
        :title="env.can_auto_setup ? '已检测到可自动部署环境' : '当前无自动部署权限或不支持自动安装，已为您生成手动操作指南'"
        :description="env.recommend_reason"
        :closable="false"
        show-icon
      />

      <div class="env-meta-row">
        <el-tag size="small" effect="plain">
          系统：{{ env.distro_name || env.platform }}
        </el-tag>
        <el-tag size="small" :type="env.is_root || env.has_passwordless_sudo ? 'success' : 'info'" effect="plain">
          系统权限：{{ env.is_root ? 'root' : env.has_passwordless_sudo ? '免密 sudo' : '普通用户' }}
        </el-tag>
        <el-tag size="small" :type="env.docker.available ? 'success' : 'info'" effect="plain">
          Docker：{{ env.docker.available ? (env.docker.running ? '可用（容器运行中）' : '可用') : (env.docker.installed ? '已安装但无权限' : '未安装') }}
        </el-tag>
        <el-tag
          v-if="env.firewall.backend && env.firewall.backend !== 'none'"
          size="small"
          :type="env.firewall.active ? 'warning' : 'info'"
          effect="plain"
          :title="env.firewall.detail"
        >
          本机防火墙：{{ env.firewall.backend }}（{{ env.firewall.active ? '已启用' : '未启用' }}）
        </el-tag>
      </div>

      <!-- 模式自动判断与选择卡片 -->
      <div class="mode-grid">
        <div
          class="mode-card"
          :class="{
            'is-selected': selectedMode === 'native',
            'is-disabled': !env.native.available,
          }"
          @click="selectMode('native')"
        >
          <div class="mode-card-head">
            <span class="mode-title">系统原生服务 (coturn)</span>
            <div class="mode-tags">
              <el-tag v-if="env.recommended_mode === 'native'" size="small" type="success">自动推荐</el-tag>
              <el-tag v-if="env.native.running" size="small" type="primary">运行中</el-tag>
              <el-tag v-else-if="env.native.installed" size="small" type="info">已安装</el-tag>
              <el-tag v-if="!env.native.available" size="small" type="warning">无权限 / 不可用</el-tag>
            </div>
          </div>
          <p class="mode-desc">
            {{ env.native.available
              ? '通过系统包管理器安装 coturn 并由 systemd 托管，零容器开销，可自动配置本机防火墙。'
              : env.native.reason }}
          </p>
        </div>

        <div
          class="mode-card"
          :class="{
            'is-selected': selectedMode === 'docker',
            'is-disabled': !env.docker.available,
          }"
          @click="selectMode('docker')"
        >
          <div class="mode-card-head">
            <span class="mode-title">Docker 容器 (host 网络)</span>
            <div class="mode-tags">
              <el-tag v-if="env.recommended_mode === 'docker'" size="small" type="success">自动推荐</el-tag>
              <el-tag v-if="env.docker.running" size="small" type="primary">运行中</el-tag>
              <el-tag v-if="!env.docker.available" size="small" type="warning">无权限 / 不可用</el-tag>
            </div>
          </div>
          <p class="mode-desc">
            {{ env.docker.available
              ? '运行官方 coturn/coturn 镜像并启用 --network=host，不改动宿主机系统包，配置 0600 只读挂载。'
              : env.docker.reason }}
          </p>
        </div>
      </div>

      <!-- 参数配置表单 -->
      <el-form label-width="112px" size="small" class="turn-form">
        <div class="form-grid">
          <el-form-item label="公网 IP / 域名" required>
            <el-input
              v-model="form.public_host"
              placeholder="如 203.0.113.10 或 turn.example.com"
              :disabled="running"
            />
          </el-form-item>
          <el-form-item label="本机内网 IP">
            <el-input
              v-model="form.local_ip"
              placeholder="云服务器 NAT 映射内网 IP（可留空）"
              :disabled="running"
            />
          </el-form-item>
          <el-form-item label="UDP 监听端口">
            <el-input-number v-model="form.port" :min="1024" :max="65535" :disabled="running" style="width: 100%" />
          </el-form-item>
          <el-form-item label="中继端口段">
            <div class="port-range-row">
              <el-input-number v-model="form.min_port" :min="1024" :max="65520" :controls="false" :disabled="running" />
              <span class="range-sep">–</span>
              <el-input-number v-model="form.max_port" :min="1034" :max="65535" :controls="false" :disabled="running" />
            </div>
          </el-form-item>
          <el-form-item label="TURN 用户名">
            <el-input v-model="form.username" placeholder="classroom" :disabled="running" />
          </el-form-item>
          <el-form-item label="TURN 密码">
            <div class="password-row">
              <el-input
                v-model="form.password"
                show-password
                placeholder="8-64位强密码"
                :disabled="running"
              />
              <el-button :disabled="running" @click="regeneratePassword">随机</el-button>
            </div>
          </el-form-item>
        </div>

        <div v-if="canAutoRunSelected" class="options-row">
          <el-checkbox v-model="form.configure_firewall" :disabled="running">
            自动放行本机防火墙端口 (ufw / firewalld)
          </el-checkbox>
          <el-checkbox v-model="form.apply_to_config" :disabled="running">
            部署并自测通过后自动写入并保存配置
          </el-checkbox>
        </div>
      </el-form>

      <!-- 执行结果与协议自测反馈 -->
      <div v-if="setupResult" class="result-panel">
        <el-alert
          :type="setupResult.ok ? (setupResult.test_result?.public_turn?.ok ? 'success' : 'warning') : 'error'"
          :title="setupResult.message"
          :closable="false"
          show-icon
        />

        <div v-if="setupResult.steps && setupResult.steps.length" class="steps-list">
          <div v-for="(st, idx) in setupResult.steps" :key="idx" class="step-item">
            <div class="step-head">
              <el-tag
                size="small"
                :type="stepTagType(st.status)"
              >
                {{ stepStatusLabel(st.status) }}
              </el-tag>
              <span class="step-title">{{ st.title }}</span>
            </div>
            <div class="step-detail">{{ st.detail }}</div>
          </div>
        </div>
      </div>

      <!-- 手动操作与防火墙指引（无权限时默认展开，有权限时也可展开查看云安全组规则） -->
      <div class="manual-section">
        <div class="manual-header" @click="showManualGuide = !showManualGuide">
          <span class="manual-title">
            {{ canAutoRunSelected ? '云服务器安全组规则与手动部署命令（展开查看）' : '手动部署命令与防火墙配置指引' }}
          </span>
          <el-button link type="primary" size="small">
            {{ showManualGuide ? '收起' : '展开' }}
          </el-button>
        </div>

        <div v-if="showManualGuide" class="manual-body">
          <el-tabs v-model="manualTab" class="manual-tabs">
            <el-tab-pane :label="liveGuide.nativeLabel" name="native">
              <div class="cmd-toolbar">
                <span class="cmd-hint">在服务器终端以 root / sudo 执行以下完整命令：</span>
                <el-button size="small" @click="copyText(liveGuide.nativeCommands, '原生部署命令')">复制命令</el-button>
              </div>
              <pre class="cmd-block"><code>{{ liveGuide.nativeCommands }}</code></pre>
            </el-tab-pane>

            <el-tab-pane label="Docker 容器部署命令" name="docker">
              <div class="cmd-toolbar">
                <span class="cmd-hint">在已安装 Docker 的服务器终端执行（使用 host 网络避免端口映射过载）：</span>
                <el-button size="small" @click="copyText(liveGuide.dockerCommands, 'Docker 部署命令')">复制命令</el-button>
              </div>
              <pre class="cmd-block"><code>{{ liveGuide.dockerCommands }}</code></pre>
            </el-tab-pane>

            <el-tab-pane label="本机防火墙 (UFW / firewalld)" name="firewall">
              <div class="cmd-toolbar">
                <span class="cmd-hint">Ubuntu / Debian (UFW)：</span>
                <el-button size="small" @click="copyText(liveGuide.fwUfw, 'UFW 防火墙命令')">复制</el-button>
              </div>
              <pre class="cmd-block"><code>{{ liveGuide.fwUfw }}</code></pre>

              <div class="cmd-toolbar" style="margin-top: 10px">
                <span class="cmd-hint">CentOS / Rocky / OpenCloudOS (firewalld)：</span>
                <el-button size="small" @click="copyText(liveGuide.fwFirewalld, 'firewalld 防火墙命令')">复制</el-button>
              </div>
              <pre class="cmd-block"><code>{{ liveGuide.fwFirewalld }}</code></pre>
            </el-tab-pane>

            <el-tab-pane label="云服务器安全组（必填）" name="cloud">
              <el-table :data="liveGuide.cloudRules" size="small" border>
                <el-table-column prop="direction" label="方向" width="70" />
                <el-table-column prop="protocol" label="协议" width="70" />
                <el-table-column prop="port" label="端口" width="120" />
                <el-table-column prop="source" label="来源" width="105" />
                <el-table-column prop="purpose" label="说明" />
              </el-table>
              <ul class="guide-notes">
                <li v-for="(note, i) in guideNotes" :key="i">{{ note }}</li>
              </ul>
            </el-tab-pane>
          </el-tabs>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="running || detecting" @click="loadDetect">重新检测环境</el-button>
        <div class="footer-right">
          <el-button :disabled="running" @click="emit('update:modelValue', false)">关闭</el-button>
          <el-button
            v-if="env && !canAutoRunSelected"
            type="primary"
            plain
            :disabled="running || !form.public_host.trim()"
            @click="applyManualEntryToForm"
          >
            填入配置列表
          </el-button>
          <el-button
            v-if="env && canAutoRunSelected"
            type="primary"
            :loading="running"
            :disabled="!form.public_host.trim()"
            @click="runAutoSetup"
          >
            {{ running ? '正在部署并自测...' : '一键部署并测试' }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  detectRemoteDesktopTurn,
  setupRemoteDesktopTurn,
  type IceServerEntry,
  type TurnEnvInfo,
  type TurnManualGuide,
  type TurnSetupResponse,
  type TurnSetupStep,
} from '@/api/system'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  applied: [servers: IceServerEntry[], saved: boolean]
}>()

const detecting = ref(false)
const detectError = ref('')
const running = ref(false)
const env = ref<TurnEnvInfo | null>(null)
const serverGuide = ref<TurnManualGuide | null>(null)
const setupResult = ref<TurnSetupResponse | null>(null)
const selectedMode = ref<'native' | 'docker'>('native')
const showManualGuide = ref(false)
const manualTab = ref<'native' | 'docker' | 'firewall' | 'cloud'>('native')

function makeRandomPassword(length = 20): string {
  const alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
  const buf = new Uint32Array(length)
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    crypto.getRandomValues(buf)
  } else {
    for (let i = 0; i < length; i++) buf[i] = Math.floor(Math.random() * alphabet.length)
  }
  return Array.from(buf, (v) => alphabet[v % alphabet.length]).join('')
}

const form = reactive({
  public_host: '',
  local_ip: '',
  port: 3478,
  min_port: 50000,
  max_port: 50500,
  username: 'classroom',
  password: makeRandomPassword(),
  realm: 'classroom.local',
  configure_firewall: true,
  apply_to_config: true,
})

function regeneratePassword() {
  form.password = makeRandomPassword()
}

function defaultBrowserHost(): string {
  if (typeof window === 'undefined') return ''
  const h = (window.location?.hostname || '').trim()
  if (!h || h === 'localhost' || h === '127.0.0.1' || h === '::1') return ''
  return h
}

const canAutoRunSelected = computed(() => {
  if (!env.value) return false
  if (selectedMode.value === 'native') return !!env.value.native.available
  if (selectedMode.value === 'docker') return !!env.value.docker.available
  return false
})

function selectMode(mode: 'native' | 'docker') {
  if (!env.value || running.value) return
  if (mode === 'native' && !env.value.native.available) return
  if (mode === 'docker' && !env.value.docker.available) return
  selectedMode.value = mode
}

const isRhelFamily = computed(() => {
  if (!env.value) return false
  const pkg = env.value.pkg_manager || ''
  if (pkg === 'dnf' || pkg === 'yum') return true
  const combined = `${env.value.distro_id || ''} ${env.value.distro_like || ''}`.toLowerCase()
  return ['centos', 'rhel', 'rocky', 'almalinux', 'fedora', 'opencloudos', 'anolis'].some((k) => combined.includes(k))
})

const IPV4_LITERAL_RE = /^(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/

const DENIED_PEER_IPS = [
  '0.0.0.0-0.255.255.255',
  '10.0.0.0-10.255.255.255',
  '100.64.0.0-100.127.255.255',
  '127.0.0.0-127.255.255.255',
  '169.254.0.0-169.254.255.255',
  '172.16.0.0-172.31.255.255',
  '192.168.0.0-192.168.255.255',
  '::1',
  'fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  'fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  '::ffff:0.0.0.0-::ffff:0.255.255.255',
  '::ffff:10.0.0.0-::ffff:10.255.255.255',
  '::ffff:100.64.0.0-::ffff:100.127.255.255',
  '::ffff:127.0.0.0-::ffff:127.255.255.255',
  '::ffff:169.254.0.0-::ffff:169.254.255.255',
  '::ffff:172.16.0.0-::ffff:172.31.255.255',
  '::ffff:192.168.0.0-::ffff:192.168.255.255',
]

const liveGuide = computed(() => {
  const pub = form.public_host.trim() || env.value?.suggested_public_host || '<服务器公网IP>'
  const loc = form.local_ip.trim() || env.value?.local_ip || ''
  const port = form.port || 3478
  const minPort = form.min_port || 50000
  const maxPort = form.max_port || 50500
  const user = form.username.trim() || 'classroom'
  const pass = form.password.trim() || '<请替换为强密码>'
  const realm = form.realm.trim() || 'classroom.local'
  const rhel = isRhelFamily.value
  const confPath = rhel ? '/etc/coturn/turnserver.conf' : '/etc/turnserver.conf'
  const svcGroup = rhel ? 'coturn' : 'turnserver'
  const installCmd = rhel
    ? 'sudo dnf install -y epel-release && sudo dnf install -y coturn'
    : 'sudo apt update && sudo apt install -y coturn'

  const isIpv4 = IPV4_LITERAL_RE.test(pub)
  const pubIpLine = isIpv4
    ? `PUBLIC_IP="${pub}"`
    : pub.startsWith('<')
      ? 'PUBLIC_IP="<请替换为服务器公网IPv4>"'
      : `PUBLIC_IP=$(getent ahostsv4 "${pub.replace(/["`$\\]/g, '')}" | awk 'NR==1{print $1}')`
  const localIpLine = loc ? `LOCAL_IP="${loc}"` : "LOCAL_IP=$(hostname -I | awk '{print $1}')"
  const extShellExpr = loc && isIpv4 && loc === pub ? '"${PUBLIC_IP}"' : '"${PUBLIC_IP}/${LOCAL_IP}"'

  const staticConfLines = [
    `listening-port=${port}`,
    'listening-ip=0.0.0.0',
    `min-port=${minPort}`,
    `max-port=${maxPort}`,
    'fingerprint',
    'lt-cred-mech',
    `user=${user}:${pass}`,
    `realm=${realm}`,
    'stale-nonce=600',
    'total-quota=200',
    'user-quota=50',
    'no-tls',
    'no-dtls',
    'no-cli',
    'no-tcp-relay',
    'no-loopback-peers',
    'no-multicast-peers',
    ...DENIED_PEER_IPS.map((r) => `denied-peer-ip=${r}`),
  ]

  const nativeLines = [
    installCmd,
    pubIpLine,
    localIpLine,
    '{',
    `  printf 'external-ip=%s\\n' ${extShellExpr}`,
    "  cat <<'EOF'",
    ...staticConfLines,
    'EOF',
    `} | sudo tee ${confPath} > /dev/null`,
    `sudo chown root:${svcGroup} ${confPath} 2>/dev/null || true`,
    `sudo chmod 640 ${confPath}`,
  ]
  if (!rhel) {
    nativeLines.push("sudo sed -i 's/^#TURNSERVER_ENABLED=1/TURNSERVER_ENABLED=1/' /etc/default/coturn 2>/dev/null || true")
  }
  nativeLines.push('sudo systemctl enable --now coturn', 'sudo systemctl status coturn --no-pager')

  const dockerConf = '/opt/classroom-coturn/turnserver.conf'
  const dockerLines = [
    'sudo mkdir -p /opt/classroom-coturn',
    pubIpLine,
    localIpLine,
    '{',
    `  printf 'external-ip=%s\\n' ${extShellExpr}`,
    "  cat <<'EOF'",
    ...staticConfLines,
    'log-file=stdout',
    'pidfile=/tmp/turnserver.pid',
    'userdb=/tmp/turndb',
    'EOF',
    `} | sudo tee ${dockerConf} > /dev/null`,
    `sudo chown 65534:65534 ${dockerConf}`,
    `sudo chmod 600 ${dockerConf}`,
    'docker rm -f classroom-coturn 2>/dev/null || true',
    'docker run -d --name classroom-coturn --restart=always --network=host \\',
    `  -v ${dockerConf}:/etc/coturn/turnserver.conf:ro \\`,
    '  coturn/coturn:latest --log-file=stdout -c /etc/coturn/turnserver.conf',
  ]

  const fwUfw = [
    `sudo ufw allow ${port}/udp`,
    `sudo ufw allow ${port}/tcp`,
    `sudo ufw allow ${minPort}:${maxPort}/udp`,
    'sudo ufw reload',
  ].join('\n')

  const fwFirewalld = [
    `sudo firewall-cmd --permanent --add-port=${port}/udp`,
    `sudo firewall-cmd --permanent --add-port=${port}/tcp`,
    `sudo firewall-cmd --permanent --add-port=${minPort}-${maxPort}/udp`,
    'sudo firewall-cmd --reload',
  ].join('\n')

  const cloudRules = [
    { direction: '入站', protocol: 'UDP', port: String(port), source: '0.0.0.0/0', purpose: 'STUN/TURN 协商与控制（必填）' },
    { direction: '入站', protocol: 'UDP', port: `${minPort}-${maxPort}`, source: '0.0.0.0/0', purpose: 'TURN 媒体中继端口段（必填）' },
    { direction: '入站', protocol: 'TCP', port: String(port), source: '0.0.0.0/0', purpose: '浏览器备用（可选，原生学生端走 UDP）' },
  ]

  return {
    nativeLabel: rhel ? 'RHEL / CentOS / Rocky 原生命令' : 'Ubuntu / Debian 原生命令',
    nativeCommands: nativeLines.join('\n'),
    dockerCommands: dockerLines.join('\n'),
    fwUfw,
    fwFirewalld,
    cloudRules,
  }
})

const guideNotes = computed(() => {
  if (serverGuide.value?.notes?.length) return serverGuide.value.notes
  return [
    '原生 C++ 学生端底层 libjuice 仅支持 UDP TURN（turn:地址:端口），不要配置 ?transport=tcp 或 turns:。',
    '云服务器安全组必须同时放行 UDP 监听端口和 UDP 中继端口段，仅开本机防火墙不够。',
    '若公网入口填写域名，请确保 external-ip 使用对应的公网 IPv4 地址。',
  ]
})

function stepTagType(status: TurnSetupStep['status']): 'success' | 'warning' | 'info' | 'danger' {
  if (status === 'ok') return 'success'
  if (status === 'warn') return 'warning'
  if (status === 'error') return 'danger'
  return 'info'
}

function stepStatusLabel(status: TurnSetupStep['status']): string {
  if (status === 'ok') return '成功'
  if (status === 'warn') return '提示'
  if (status === 'error') return '失败'
  return '跳过'
}

async function copyText(text: string, label: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    ElMessage.success(`${label}已复制到剪贴板`)
  } catch {
    ElMessage.warning('复制失败，请手动选中文本复制')
  }
}

async function loadDetect() {
  detecting.value = true
  detectError.value = ''
  setupResult.value = null
  try {
    const res = await detectRemoteDesktopTurn()
    env.value = res.env
    serverGuide.value = res.manual_guide

    if (!form.public_host.trim()) {
      form.public_host = res.env.suggested_public_host || defaultBrowserHost()
    }
    if (!form.local_ip.trim() && res.env.local_ip) {
      form.local_ip = res.env.local_ip
    }

    if (res.env.recommended_mode === 'docker' && res.env.docker.available) {
      selectedMode.value = 'docker'
    } else if (res.env.recommended_mode === 'native' && res.env.native.available) {
      selectedMode.value = 'native'
    } else if (res.env.native.available) {
      selectedMode.value = 'native'
    } else if (res.env.docker.available) {
      selectedMode.value = 'docker'
    } else {
      selectedMode.value = 'native'
    }

    showManualGuide.value = !res.env.can_auto_setup
    manualTab.value = res.env.can_auto_setup ? 'cloud' : (res.env.docker.installed ? 'docker' : 'native')
  } catch (e: any) {
    detectError.value = e?.response?.data?.detail || e?.message || '环境检测失败'
  } finally {
    detecting.value = false
  }
}

async function runAutoSetup() {
  if (!form.public_host.trim()) {
    ElMessage.warning('请填写服务器公网 IP 或域名')
    return
  }
  running.value = true
  setupResult.value = null
  try {
    const res = await setupRemoteDesktopTurn({
      mode: selectedMode.value,
      public_host: form.public_host.trim(),
      local_ip: form.local_ip.trim() || undefined,
      port: form.port,
      min_port: form.min_port,
      max_port: form.max_port,
      username: form.username.trim(),
      password: form.password.trim(),
      realm: form.realm.trim() || 'classroom.local',
      configure_firewall: form.configure_firewall,
      apply_to_config: form.apply_to_config,
    })
    setupResult.value = res
    if (res.env) env.value = res.env
    if (res.manual_guide) serverGuide.value = res.manual_guide

    if (res.ok && res.ice_servers?.length) {
      emit('applied', res.ice_servers, !!res.saved_to_config)
      if (!res.test_result?.public_turn?.ok) {
        showManualGuide.value = true
        manualTab.value = 'cloud'
      }
    } else {
      showManualGuide.value = true
      if (res.status === 'permission_required' || res.status === 'unsupported') {
        manualTab.value = selectedMode.value === 'docker' ? 'docker' : 'native'
      }
    }
  } catch (e: any) {
    const msg = e?.response?.data?.detail || e?.message || '自动配置请求失败'
    setupResult.value = {
      ok: false,
      status: 'error',
      message: msg,
      steps: [],
    }
    ElMessage.error(msg)
  } finally {
    running.value = false
  }
}

function applyManualEntryToForm() {
  const host = form.public_host.trim()
  if (!host) {
    ElMessage.warning('请先填写服务器公网 IP 或域名')
    return
  }
  const port = form.port || 3478
  const servers: IceServerEntry[] = [
    { urls: `stun:${host}:${port}` },
    {
      urls: `turn:${host}:${port}`,
      username: form.username.trim() || 'classroom',
      credential: form.password.trim(),
    },
  ]
  emit('applied', servers, false)
  emit('update:modelValue', false)
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      loadDetect()
    }
  },
)
</script>

<style scoped>
.turn-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.env-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.mode-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.mode-card {
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  padding: 12px;
  background: var(--el-fill-color-lighter);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.mode-card:hover:not(.is-disabled) {
  border-color: var(--el-color-primary);
}

.mode-card.is-selected:not(.is-disabled) {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.mode-card.is-disabled {
  opacity: 0.68;
  cursor: not-allowed;
}

.mode-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}

.mode-title {
  font-weight: 600;
  font-size: 14px;
  color: var(--el-text-color-primary);
}

.mode-tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.mode-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-text-color-secondary);
}

.turn-form {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 14px 14px 4px;
  background: var(--el-bg-color);
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 16px;
}

.port-range-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
}

.port-range-row :deep(.el-input-number) {
  flex: 1;
  width: auto;
}

.range-sep {
  color: var(--el-text-color-secondary);
}

.password-row {
  display: flex;
  gap: 6px;
  width: 100%;
}

.options-row {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  padding: 4px 0 10px 112px;
}

.result-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.steps-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-lighter);
}

.step-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding-bottom: 6px;
  border-bottom: 1px dashed var(--el-border-color-lighter);
}

.step-item:last-child {
  padding-bottom: 0;
  border-bottom: none;
}

.step-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.step-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.step-detail {
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-text-color-secondary);
  padding-left: 4px;
  word-break: break-word;
}

.manual-section {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  background: var(--el-fill-color-lighter);
  overflow: hidden;
}

.manual-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  cursor: pointer;
  user-select: none;
}

.manual-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.manual-body {
  padding: 0 14px 12px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.cmd-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.cmd-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.cmd-block {
  margin: 0;
  padding: 10px 12px;
  border-radius: 6px;
  border: 1px solid var(--el-border-color);
  background: var(--el-bg-color);
  color: var(--el-text-color-primary);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  line-height: 1.5;
  overflow-x: auto;
  white-space: pre;
}

.guide-notes {
  margin: 10px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.dialog-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.footer-right {
  display: flex;
  gap: 8px;
}

@media (max-width: 720px) {
  .mode-grid,
  .form-grid {
    grid-template-columns: 1fr;
  }

  .options-row {
    padding-left: 0;
  }
}
</style>
