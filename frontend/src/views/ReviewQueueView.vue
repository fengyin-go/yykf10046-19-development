<template>
  <section class="page review-queue-page" data-testid="review-queue-page">
    <header class="page-head rc-standalone-head">
      <div>
        <h2>复核领取队列</h2>
        <p class="page-desc">
          按模型版本与低置信区间找到下一笔可办的实际模型结果，领取复核领取联，办结确认类别时引用凭据。
        </p>
      </div>
      <div class="page-actions">
        <RouterLink class="btn" to="/review" data-testid="back-to-review">返回人工复核记录</RouterLink>
      </div>
    </header>
    <ReviewClaimPanel />
  </section>
</template>

<script setup lang="ts">
import ReviewClaimPanel from '@/components/ReviewClaimPanel.vue'
</script>

<style scoped>
.rc-standalone-head {
  margin-bottom: 0;
}
.review-queue-page :deep(.review-claim-panel) {
  margin-top: 12px;
}
</style>
