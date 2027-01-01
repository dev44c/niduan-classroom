<template>
  <section class="firewall-settings" aria-label="局域网防火墙检测">
    <p>局域网防火墙</p>
    <el-alert v-if="error" :title="error" type="warning" :closable="false" show-icon />
    <el-alert v-else-if="current" :title="current.message" :type="current.status === 'configured' ? 'success' : 'warning'" :closable="false" show-icon />
    <p v-if="current" class="detail">
      {{ current.backend }} · TCP {{ current.tcp_port }} · UDP {{ (current.udp_ports || [current.udp_port]).join("、") }}
      <span v-if="current.networks.length"> · 来源：{{ current.networks.join('、') }}</span>
    </p>
    <el-button :loading="busy" :disabled="disabled" @click="run(false)">检测防火墙</el-button>
    <el-button :loading="busy" :disabled="disabled || !current?.can_repair" @click="run(true)">添加 / 更新规则</el-button>
    <p class="detail">检测和更新使用已保存的端口，仅放行局域网来源。规则已配置不代表网络一定可达；第三方安全软件、网络隔离和单位策略需另行检查。</p>
    <p class="detail">服务端同时监听固定发现入口 UDP 8079 和自定义端口。新版学生端会自动探测固定入口；旧版学生端仍需使用其中一个监听端口。不同教室请使用不同连接密钥。</p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { getFirewallStatus, repairFirewall, type FirewallStatus } from '@/api/system'

const props = defineProps<{ result?: FirewallStatus | null; disabled?: boolean }>()
const current = ref<FirewallStatus | null>(props.result ?? null)
const busy = ref(false)
const error = ref('')
let generation = 0
watch(() => props.result, value => {
  if (value) { generation++; current.value = value; error.value = ''; busy.value = false }
})
async function run(repair: boolean) {
  const id = ++generation
  busy.value = true
  error.value = ''
  try {
    const result = await (repair ? repairFirewall() : getFirewallStatus())
    if (id === generation) current.value = result
  } catch {
    if (id === generation) error.value = '防火墙检测或更新失败，请检查服务端日志后重试。'
  } finally {
    if (id === generation) busy.value = false
  }
}
onMounted(() => { if (!current.value) void run(false) })
</script>

<style scoped>
.firewall-settings { margin-top: 16px; }
.detail { color: var(--text-muted); font-size: 12px; line-height: 1.6; }
</style>
