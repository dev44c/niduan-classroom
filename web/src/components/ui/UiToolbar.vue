<template>
  <div class="ui-toolbar">
    <slot />
    <slot name="search" />
    <slot name="filters" />
    <div class="ui-toolbar__right"><slot name="right" /></div>
  </div>
</template>
<style scoped>
.ui-toolbar{display:flex;gap:10px;align-items:center;margin-bottom:16px;flex-wrap:wrap}
.ui-toolbar__right{margin-left:auto;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
@media(max-width:900px){.ui-toolbar{gap:8px}.ui-toolbar__right{margin-left:0;width:100%}}
</style>
