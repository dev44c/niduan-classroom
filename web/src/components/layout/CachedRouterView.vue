<template>
  <router-view v-slot="{ Component, route }">
    <keep-alive :include="cachedPaths" :max="15">
      <component
        v-if="Component"
        :is="wrapWithPathName(Component, route.path)"
        :key="route.path"
      />
    </keep-alive>
  </router-view>
</template>

<script setup lang="ts">
/**
 * 带缓存的嵌套 <router-view>，给「带子路由的容器页」（文件传输/题库/作业/应用管控/
 * 网络管控/学生管理/积分商城/系统策略）的内层用。
 *
 * 为什么需要它：MainLayout 顶层 keep-alive 只能缓存「容器组件本身」（el-tabs 外壳 +
 * 它自己的 ref 状态）。但真正的数据视图是容器里嵌套 router-view 渲染的叶子组件。
 * Vue 的 keep-alive 失活子树仍会响应路由变化 —— 切到别的顶级标签时，全局路由变了，
 * 容器内层那个**未被缓存**的 router-view 会因「当前路由不再匹配本 section」而把叶子卸载；
 * 切回来时叶子重新挂载 → 数据被刷新、状态丢失。
 *
 * 这里在内层再加一道 keep-alive，把访问过的叶子按 path 缓存住，使其在父标签存活期间
 * 不被卸载。配合 MainLayout 的强制命名包装（include 按 path 命中），两级缓存即生效。
 */
import { ref, watch, h, defineComponent, type Component as VueComponent } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()

// 记录本层渲染过的叶子 path，使其常驻缓存。用全局 route.path 即可：
// 本层 router-view 只会匹配本 section 的子路由，其它 section 的 path 进入列表也只是
// 无用条目（keep-alive 按组件 name 匹配，匹配不到即忽略），不影响正确性。
const cachedPaths = ref<string[]>([])
watch(
  () => route.path,
  (p) => {
    if (p && !cachedPaths.value.includes(p)) {
      cachedPaths.value = [...cachedPaths.value, p]
    }
  },
  { immediate: true },
)

// 与 MainLayout 同样的「强制命名」技巧：把叶子组件包一层、强制 name = 叶子 path，
// 使 include（也用 path）稳定命中 —— 不依赖叶子是否声明 defineOptions({ name })。
const wrappers = new Map<string, VueComponent>()
function wrapWithPathName(comp: VueComponent, name: string): VueComponent {
  if (!name) return comp
  let wrapper = wrappers.get(name)
  if (!wrapper) {
    wrapper = defineComponent({
      name,
      render: () => h(comp),
    })
    wrappers.set(name, wrapper)
  }
  return wrapper
}
</script>
