<template>
  <section class="review-claim-panel" data-testid="review-queue" :data-model="model">
    <div class="rc-head">
      <div class="rc-head-text">
        <h3 class="rc-title">复核领取队列 · 复核领取联</h3>
        <p class="rc-desc">
          按<b>模型版本</b>与<b>低置信区间</b>筛选仍待人工办理的实际模型结果；点击「领取」原子签发绑定该预测的
          <b>复核领取联凭据</b>，同一预测同一时间只有一位经办人能领取成功。办结确认类别时必须引用凭据，
          系统会校验预测身份、领取资格与人工决定；列表因新结果插入而翻页时，可用「定位原案」按预测 ID/编号找回未办原件。
        </p>
      </div>
      <label class="rc-operator">
        <span>当前专员（经办人）</span>
        <input v-model="operator" class="rc-operator-input" data-testid="queue-operator" @change="onOperatorChange" />
      </label>
    </div>

    <form class="filter-bar rc-filters" data-testid="queue-filter-form" @submit.prevent="applyFilters">
      <label class="filter-item rc-model-item">
        <span>模型版本（所选模型）</span>
        <select v-model="model" data-testid="queue-model">
          <option value="">全部模型</option>
          <option v-for="option in models" :key="option" :value="option">{{ option }}</option>
        </select>
      </label>
      <label class="filter-item">
        <span>置信度下限（%）</span>
        <input v-model="confMin" type="number" step="0.1" min="0" max="100" data-testid="queue-conf-min" placeholder="0" />
      </label>
      <label class="filter-item">
        <span>置信度上限（%）</span>
        <input v-model="confMax" type="number" step="0.1" min="0" max="100" data-testid="queue-conf-max" placeholder="50" />
      </label>
      <button class="btn primary" data-testid="queue-query" type="submit" :disabled="loading">
        {{ loading ? '筛选中…' : '筛选待办' }}
      </button>
      <button class="btn ghost" data-testid="queue-reset" type="button" @click="resetAll">重置条件</button>
      <span class="rc-counts" data-testid="queue-counts">
        可领 <strong>{{ claimableCount }}</strong> · 已被领取 <strong>{{ claimedCount }}</strong> · 本页 {{ rows.length }}
      </span>
    </form>

    <form class="rc-locate-bar" data-testid="locate-form" @submit.prevent="applyLocate">
      <label class="rc-locate-input">
        <span>重新定位原案</span>
        <input
          v-model="locateInput"
          data-testid="locate-input"
          placeholder="输入预测记录 ID 或预测编号，如 12 / PRED-V4-002"
        />
      </label>
      <button class="btn" data-testid="locate-button" type="submit">定位</button>
      <span class="rc-locate-result" data-testid="locate-result" :class="{ 'rc-locate-bad': locateInfo && !locateInfo.found }">
        {{ locateText }}
      </span>
    </form>

    <p v-if="errorMessage" class="error-text rc-banner" data-testid="queue-error" role="alert">{{ errorMessage }}</p>
    <p v-if="claimError" class="error-text rc-banner" data-testid="claim-error" role="alert">{{ claimError }}</p>
    <p v-if="notice" class="rc-notice rc-banner" data-testid="queue-notice" role="status">{{ notice }}</p>

    <div class="table-scroll rc-table-scroll">
      <table class="data-table rc-table">
        <thead>
          <tr>
            <th>预测ID</th>
            <th>预测编号 / 案例</th>
            <th>模型版本</th>
            <th>预测类别</th>
            <th>置信度</th>
            <th>队列状态</th>
            <th>领取联 / 经办人</th>
            <th>领取与办结</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in rows"
            :key="String(row.id)"
            :data-testid="`queue-row-${row.id}`"
            data-queue-row="true"
            :data-prediction-id="row.id"
            :data-prediction-ref="String(row['案例编号'] ?? '')"
            :data-model="String(row['模型版本'] ?? '')"
            :data-confidence="row.confidence_value ?? ''"
            :data-claim-state="row.claimable ? '可领取' : '已领取'"
            :data-focus="focusId === String(row.id) ? 'true' : 'false'"
            :class="{ 'rc-focused-row': focusId === String(row.id) }"
          >
            <td class="rc-id-cell">{{ row.id }}</td>
            <td>{{ row['案例编号'] ?? row['登记编号'] ?? '—' }}</td>
            <td><span class="rc-model-tag" :data-testid="`queue-model-tag-${row.id}`">{{ row['模型版本'] ?? '—' }}</span></td>
            <td>{{ row['预测类别'] ?? '—' }}</td>
            <td>
              <span class="rc-conf" :class="{ 'rc-conf-low': row.confidence_value != null && row.confidence_value <= Number(confMax || 50) }">
                {{ row['置信度'] ?? '—' }}
                <small v-if="row.confidence_value != null">（数值 {{ row.confidence_value }}）</small>
              </span>
            </td>
            <td>
              <span v-if="row.claimable" class="rc-badge rc-badge-open" data-testid="queue-state-open">待领取</span>
              <span v-else class="rc-badge rc-badge-held" data-testid="queue-state-held">
                已领取{{ row.active_ticket?.claimant ? ` · ${row.active_ticket.claimant}` : '' }}
              </span>
              <span v-if="focusId === String(row.id)" class="rc-focus-flag" data-testid="queue-focus-flag">已定位</span>
            </td>
            <td class="rc-ticket-cell">
              <template v-if="row.active_ticket">
                <code class="rc-ticket-no">{{ row.active_ticket.ticket_no }}</code>
                <br />
                <small class="rc-muted">{{ row.active_ticket.claimed_at }} · {{ row.active_ticket.claimant }}</small>
              </template>
              <span v-else class="rc-muted">—</span>
            </td>
            <td class="row-actions rc-row-actions">
              <button
                v-if="row.claimable"
                class="btn primary rc-claim-btn"
                type="button"
                :data-testid="`claim-button-${row.id}`"
                :disabled="claimingId === row.id"
                @click="claimRow(row)"
              >
                {{ claimingId === row.id ? '领取中…' : '领取' }}
              </button>
              <button
                v-else-if="row.active_ticket?.claimant === operator.trim()"
                class="btn rc-complete-row"
                type="button"
                :data-testid="`complete-button-${row.id}`"
                @click="openRowComplete(row)"
              >
                去办结
              </button>
              <span v-else class="rc-taken-text" :data-testid="`taken-text-${row.id}`">
                已被{{ row.active_ticket?.claimant ?? '他人' }}领取
              </span>
              <button
                class="link rc-locate-link"
                type="button"
                :data-testid="`locate-link-${row.id}`"
                @click="pinRow(row)"
              >
                定位此原案
              </button>
            </td>
          </tr>
          <tr v-if="!rows.length && !loading">
            <td colspan="8" class="empty-state" data-testid="queue-empty">
              当前模型与分数区间下没有可领待办预测；可调整模型 / 区间，或等待新一轮结果插入。
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="rc-pager">
      <button class="btn" type="button" data-testid="queue-prev" :disabled="page <= 1 || loading" @click="gotoPage(page - 1)">
        上一页
      </button>
      <span class="rc-page-info" data-testid="queue-page-info">第 {{ page }} / {{ totalPages }} 页 · 共 {{ total }} 条</span>
      <button class="btn" type="button" data-testid="queue-next" :disabled="page >= totalPages || loading" @click="gotoPage(page + 1)">
        下一页
      </button>
      <label class="rc-size-label">
        每页
        <select v-model.number="size" data-testid="queue-size" @change="changeSize">
          <option :value="5">5</option>
          <option :value="10">10</option>
          <option :value="20">20</option>
          <option :value="50">50</option>
        </select>
        条
      </label>
    </div>

    <div v-if="currentTicket" class="rc-ticket-card" data-testid="claim-ticket" :data-ticket-no="currentTicket.ticket_no">
      <div class="rc-ticket-card-head">
        <h4>复核领取联已签发</h4>
        <span class="rc-badge rc-badge-open">{{ currentTicket.status }}</span>
      </div>
      <dl class="rc-ticket-dl">
        <dt>领取联编号</dt>
        <dd><code data-testid="claim-ticket-no">{{ currentTicket.ticket_no }}</code></dd>
        <dt>领取凭据</dt>
        <dd class="rc-token-line">
          <code data-testid="claim-ticket-token">{{ currentTicket.token }}</code>
          <button class="link" type="button" data-testid="copy-token" @click="copyToken(currentTicket?.token ?? '')">复制凭据</button>
        </dd>
        <dt>绑定的实际模型结果</dt>
        <dd>
          预测 #{{ currentTicket.prediction_id }} · {{ currentTicket.prediction_ref }} ·
          模型 {{ currentTicket.model_version ?? '—' }} · 置信度 {{ currentTicket.confidence ?? '—' }}
        </dd>
        <dt>经办人 / 领取时间</dt>
        <dd>{{ currentTicket.claimant }} · {{ currentTicket.claimed_at }}</dd>
      </dl>
      <div class="page-actions">
        <button class="btn primary" type="button" data-testid="open-complete" @click="openComplete(currentTicket)">
          凭此领取联填写人工决定并办结
        </button>
        <button class="btn ghost" type="button" @click="currentTicket = null">收起联单</button>
      </div>
    </div>

    <div class="rc-mine">
      <div class="rc-mine-head">
        <h4>我的领取联（{{ operator.trim() || '未署名专员' }}）</h4>
        <button class="btn ghost" type="button" data-testid="my-claims-refresh" :disabled="myLoading" @click="loadMyTickets">
          {{ myLoading ? '刷新中…' : '刷新我的联单' }}
        </button>
      </div>
      <div class="table-scroll">
        <table class="data-table rc-mine-table">
          <thead>
            <tr>
              <th>领取联编号</th>
              <th>绑定预测</th>
              <th>模型 / 置信度</th>
              <th>状态</th>
              <th>领取 / 办结时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="ticket in myTickets" :key="String(ticket.id)" :data-testid="`my-ticket-row-${ticket.id}`">
              <td><code>{{ ticket.ticket_no }}</code></td>
              <td>#{{ ticket.prediction_id }} · {{ ticket.prediction_ref }}</td>
              <td>{{ ticket.model_version ?? '—' }} / {{ ticket.confidence ?? '—' }}</td>
              <td>
                <span
                  class="rc-badge"
                  :class="ticket.status === '有效' ? 'rc-badge-open' : ticket.status === '已办结' ? 'rc-badge-done' : 'rc-badge-released'"
                  data-testid="my-ticket-status"
                >{{ ticket.status }}</span>
                <div v-if="ticket.final_category" class="rc-muted">最终类别：{{ ticket.final_category }}</div>
              </td>
              <td>
                <small class="rc-muted">{{ ticket.claimed_at }}</small>
                <br />
                <small class="rc-muted">{{ ticket.completed_at ?? ticket.released_at ?? '—' }}</small>
              </td>
              <td class="row-actions">
                <button
                  v-if="ticket.status === '有效'"
                  class="btn primary"
                  type="button"
                  :data-testid="`my-complete-${ticket.id}`"
                  @click="openComplete(ticket)"
                >
                  办结
                </button>
                <button
                  v-if="ticket.status === '有效'"
                  class="btn ghost"
                  type="button"
                  :data-testid="`my-release-${ticket.id}`"
                  @click="releaseMy(ticket)"
                >
                  释放
                </button>
                <span v-if="ticket.status !== '有效'" class="rc-muted">已结束</span>
              </td>
            </tr>
            <tr v-if="!myTickets.length">
              <td colspan="6" class="empty-state" data-testid="my-claims-empty">还没有领取联：在上方队列对低分预测点击「领取」。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-if="showComplete" class="modal-backdrop" data-testid="complete-modal" @click.self="showComplete = false">
      <form class="modal rc-complete-modal" data-testid="complete-form" @submit.prevent="submitComplete">
        <h3>确认类别 · 消费复核领取联</h3>
        <p class="rc-modal-hint">
          提交时后端将校验：① 本次预测身份与领取联绑定的实际模型结果一致；② 领取联有效且属于当前领取资格；
          ③ 已填写人工最终类别。凭据只能办结其绑定的那一次预测。
        </p>
        <label class="create-field">
          <span>领取凭据（token 或领取联编号）</span>
          <input v-model="completeForm.token" data-testid="complete-token" required placeholder="ct_… 或 LJ-…" />
        </label>
        <div class="rc-form-grid">
          <label class="create-field">
            <span>本次预测记录 ID（身份校验）</span>
            <input v-model="completeForm.prediction_id" data-testid="complete-prediction-id" placeholder="例如 12" />
          </label>
          <label class="create-field">
            <span>预测编号</span>
            <input v-model="completeForm.prediction_ref" data-testid="complete-prediction-ref" readonly />
          </label>
        </div>
        <label class="create-field">
          <span>人工确认最终类别 <em>*</em></span>
          <input
            v-model="completeForm.category"
            list="rc-category-options"
            data-testid="complete-category"
            required
            placeholder="例如：账单咨询"
          />
          <datalist id="rc-category-options">
            <option v-for="category in categoryOptions" :key="category" :value="category"></option>
          </datalist>
        </label>
        <label class="create-field">
          <span>复核意见（人工决定说明）</span>
          <textarea v-model="completeForm.opinion" rows="3" data-testid="complete-opinion" placeholder="核对案例描述、模型依据与低置信原因后的人工判断"></textarea>
        </label>
        <p v-if="completeError" class="error-text rc-banner" data-testid="complete-error" role="alert">{{ completeError }}</p>
        <div class="page-actions">
          <button class="btn" type="button" data-testid="complete-cancel" @click="showComplete = false">取消</button>
          <button class="btn primary" type="submit" data-testid="complete-submit" :disabled="completing">
            {{ completing ? '办结中…' : '确认类别并办结' }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  claimPrediction,
  completeClaim,
  fetchQueue,
  listClaims,
  modelValue,
  releaseClaim,
  type QueueItem,
  type QueueLocate,
  type QueueTicketSummary,
} from '@/api/review-queue'

const route = useRoute()
const router = useRouter()

const OPERATOR_KEY = 'review-claim-operator'
const STATE_KEY = 'review-claim-queue-state'

type SavedState = {
  operator?: string
  model?: string
  min?: string
  max?: string
  page?: number
  focus?: string
}

function loadSavedState(): SavedState {
  try {
    return JSON.parse(localStorage.getItem(STATE_KEY) || '{}') as SavedState
  } catch {
    return {}
  }
}

const savedState = loadSavedState()
function queryString(key: string): string {
  const value = route.query[key]
  return typeof value === 'string' ? value : ''
}

const operator = ref(queryString('operator') || localStorage.getItem(OPERATOR_KEY) || savedState.operator || '专员甲')
const model = ref(queryString('model') || savedState.model || '')
const confMin = ref(queryString('min') || savedState.min || '0')
const confMax = ref(queryString('max') || savedState.max || '50')
const page = ref(Math.max(1, Number(queryString('page') || savedState.page || 1)))
const size = ref(10)
const locateInput = ref(queryString('focus') || savedState.focus || '')
const locateParam = ref(locateInput.value.trim())
const focusId = ref('')

const rows = ref<QueueItem[]>([])
const total = ref(0)
const locateInfo = ref<QueueLocate | null>(null)
const models = ref<string[]>([])
const claimableCount = ref(0)
const claimedCount = ref(0)
const loading = ref(false)
const errorMessage = ref('')
const claimError = ref('')
const notice = ref('')
const claimingId = ref<number | null>(null)

const currentTicket = ref<QueueTicketSummary | null>(null)
const myTickets = ref<QueueTicketSummary[]>([])
const myLoading = ref(false)

const showComplete = ref(false)
const completing = ref(false)
const completeError = ref('')
const completeForm = ref({ token: '', prediction_id: '', prediction_ref: '', category: '', opinion: '' })

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / size.value)))

const categoryOptions = computed(() => {
  const values = new Set<string>()
  rows.value.forEach((row) => {
    const category = String(row['预测类别'] ?? '').trim()
    if (category) values.add(category)
  })
  myTickets.value.forEach((ticket) => {
    if (ticket.final_category) values.add(ticket.final_category)
  })
  return Array.from(values)
})

const locateText = computed(() => {
  const info = locateInfo.value
  const key = locateInput.value.trim()
  if (!info) return key ? '尚未执行定位' : ''
  if (info.found) {
    return `已定位原案 #${info.prediction_id}（${info.prediction_ref}）：第 ${info.page} 页第 ${info.position_in_page} 行，仍在当前筛选下${info.claimable ? '且可领取' : '（已被领取）'}。`
  }
  if (info.reason === 'prediction_not_found') {
    return `未找到编号为「${info.locate ?? key}」的预测记录，请核对 ID / 预测编号。`
  }
  return `原案 #${info.prediction_id}（${info.prediction_ref}，模型 ${info.model_version ?? '—'}，置信度 ${info.confidence ?? '—'}）不在当前模型 / 区间筛选内，请放宽条件后再定位。`
})

function persistState(): void {
  try {
    localStorage.setItem(OPERATOR_KEY, operator.value)
    localStorage.setItem(STATE_KEY, JSON.stringify({
      operator: operator.value,
      model: model.value,
      min: confMin.value,
      max: confMax.value,
      page: page.value,
      focus: locateParam.value,
    } satisfies SavedState))
  } catch {
    // 本地存储不可用时（隐私模式等）不影响接口流程。
  }
}

function syncUrl(): void {
  const query: Record<string, string> = {}
  if (model.value) query.model = model.value
  query.min = confMin.value || '0'
  query.max = confMax.value || '50'
  query.page = String(page.value)
  if (locateParam.value) query.focus = locateParam.value
  if (operator.value.trim()) query.operator = operator.value.trim()
  void router.replace({ query })
  persistState()
}

function confidenceNumber(value: string): number | undefined {
  if (value.trim() === '') return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

let requestSequence = 0

async function reload(): Promise<void> {
  const current = ++requestSequence
  loading.value = true
  errorMessage.value = ''
  try {
    const data = await fetchQueue({
      model: model.value || undefined,
      conf_min: confidenceNumber(confMin.value),
      conf_max: confidenceNumber(confMax.value),
      page: page.value,
      size: size.value,
      locate: locateParam.value || undefined,
    })
    if (current !== requestSequence) return
    rows.value = data.items
    total.value = data.total
    page.value = data.page
    locateInfo.value = data.locate
    models.value = data.models.map((option) => modelValue(option))
    claimableCount.value = data.counts.claimable
    claimedCount.value = data.counts.claimed
    if (data.locate?.found && data.locate.prediction_id != null) {
      focusId.value = String(data.locate.prediction_id)
      await nextTick()
      document
        .querySelector(`[data-testid="queue-row-${data.locate.prediction_id}"]`)
        ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    } else if (!locateParam.value) {
      focusId.value = ''
    }
  } catch (error) {
    if (current === requestSequence) {
      errorMessage.value = error instanceof Error ? error.message : '领取队列读取失败'
    }
  } finally {
    if (current === requestSequence) loading.value = false
  }
}

async function applyFilters(): Promise<void> {
  page.value = 1
  locateParam.value = ''
  locateInput.value = ''
  focusId.value = ''
  claimError.value = ''
  await reload()
  syncUrl()
}

async function applyLocate(): Promise<void> {
  locateParam.value = locateInput.value.trim()
  page.value = 1
  claimError.value = ''
  await reload()
  syncUrl()
}

function resetAll(): void {
  model.value = ''
  confMin.value = '0'
  confMax.value = '50'
  locateInput.value = ''
  locateParam.value = ''
  focusId.value = ''
  page.value = 1
  claimError.value = ''
  notice.value = ''
  void reload().then(syncUrl)
}

async function gotoPage(target: number): Promise<void> {
  if (target < 1 || target > totalPages.value || loading.value) return
  page.value = target
  locateParam.value = ''
  focusId.value = ''
  await reload()
  syncUrl()
}

function changeSize(): void {
  page.value = 1
  locateParam.value = ''
  focusId.value = ''
  void reload().then(syncUrl)
}

async function pinRow(row: QueueItem): Promise<void> {
  locateInput.value = String(row.id)
  locateParam.value = String(row.id)
  page.value = 1
  await reload()
  syncUrl()
}

function onOperatorChange(): void {
  currentTicket.value = null
  try {
    localStorage.setItem(OPERATOR_KEY, operator.value)
  } catch {
    // ignore
  }
  void loadMyTickets()
  syncUrl()
}

async function loadMyTickets(): Promise<void> {
  myLoading.value = true
  try {
    const data = await listClaims(operator.value.trim() || '专员甲')
    myTickets.value = data.items
  } catch {
    myTickets.value = []
  } finally {
    myLoading.value = false
  }
}

async function claimRow(row: QueueItem): Promise<void> {
  claimError.value = ''
  notice.value = ''
  claimingId.value = row.id
  try {
    const result = await claimPrediction({
      prediction_id: row.id,
      claimant: operator.value.trim() || '专员甲',
      model: model.value || undefined,
      conf_min: confidenceNumber(confMin.value),
      conf_max: confidenceNumber(confMax.value),
    })
    if (!result.ok) {
      claimError.value = result.message || '领取失败，该预测可能已被其他专员领取'
      await reload()
      return
    }
    const ticket = result.ticket ?? result.claim ?? null
    currentTicket.value = ticket
    completeForm.value = {
      token: ticket?.token ?? '',
      prediction_id: String(ticket?.prediction_id ?? row.id),
      prediction_ref: ticket?.prediction_ref ?? String(row['案例编号'] ?? ''),
      category: String(row['预测类别'] ?? ''),
      opinion: '',
    }
    notice.value = result.message || '领取成功，已签发复核领取联'
    showComplete.value = true
    await Promise.all([reload(), loadMyTickets()])
    syncUrl()
  } catch (error) {
    claimError.value = error instanceof Error ? error.message : '领取请求失败'
  } finally {
    claimingId.value = null
  }
}

function openComplete(ticket?: QueueTicketSummary | null, row?: QueueItem): void {
  const source = ticket ?? currentTicket.value
  completeForm.value = {
    token: source?.token ?? completeForm.value.token,
    prediction_id: String(source?.prediction_id ?? row?.id ?? completeForm.value.prediction_id ?? ''),
    prediction_ref: String(source?.prediction_ref ?? row?.['案例编号'] ?? completeForm.value.prediction_ref ?? ''),
    category: completeForm.value.category || (row ? String(row['预测类别'] ?? '') : (source?.final_category ?? '')),
    opinion: completeForm.value.opinion,
  }
  completeError.value = ''
  showComplete.value = true
}

async function openRowComplete(row: QueueItem): Promise<void> {
  if (!myTickets.value.length) await loadMyTickets()
  const mine = myTickets.value.find((ticket) => ticket.prediction_id === row.id && ticket.status === '有效')
  openComplete(mine ?? row.active_ticket ?? null, row)
}

async function submitComplete(): Promise<void> {
  if (!completeForm.value.category.trim()) {
    completeError.value = '请填写人工确认的最终类别'
    return
  }
  completing.value = true
  completeError.value = ''
  try {
    const result = await completeClaim({
      token: completeForm.value.token.trim(),
      prediction_id: completeForm.value.prediction_id === '' ? undefined : Number(completeForm.value.prediction_id),
      prediction_ref: completeForm.value.prediction_ref.trim() || undefined,
      final_category: completeForm.value.category.trim(),
      opinion: completeForm.value.opinion.trim(),
      claimant: operator.value.trim() || '专员甲',
    })
    if (!result.ok) {
      completeError.value = result.message || '办结被拒绝'
      return
    }
    showComplete.value = false
    currentTicket.value = null
    notice.value = result.message || '复核办结成功'
    await Promise.all([reload(), loadMyTickets()])
    syncUrl()
  } catch (error) {
    completeError.value = error instanceof Error ? error.message : '办结请求失败'
  } finally {
    completing.value = false
  }
}

async function releaseMy(ticket: QueueTicketSummary): Promise<void> {
  try {
    const result = await releaseClaim(ticket.ticket_no, {
      claimant: operator.value.trim() || '专员甲',
      reason: '专员主动释放',
    })
    if (!result.ok) {
      claimError.value = result.message || '释放失败'
      return
    }
    notice.value = result.message || '领取联已释放'
    if (currentTicket.value?.ticket_no === ticket.ticket_no) currentTicket.value = null
    await Promise.all([reload(), loadMyTickets()])
  } catch (error) {
    claimError.value = error instanceof Error ? error.message : '释放请求失败'
  }
}

async function copyToken(token: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(token)
    notice.value = '领取凭据已复制，办结时粘贴到凭据框即可'
  } catch {
    notice.value = '复制失败：请手动选择凭据文本复制'
  }
}

onMounted(() => {
  void reload()
  void loadMyTickets()
})
</script>

<style scoped>
.review-claim-panel {
  background: #fff;
  border: 1px solid var(--border, #d8dee6);
  border-radius: 12px;
  padding: 18px;
  margin: 18px 0 26px;
}
.rc-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: flex-start;
  flex-wrap: wrap;
}
.rc-title {
  margin: 0 0 6px;
  font-size: 20px;
  color: #173c32;
}
.rc-desc {
  margin: 0;
  max-width: 880px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--muted, #50665e);
}
.rc-operator {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted, #50665e);
  min-width: 180px;
}
.rc-operator-input {
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  font: inherit;
}
.rc-filters {
  margin-top: 14px;
  align-items: flex-end;
}
.rc-model-item select {
  min-width: 150px;
  font: inherit;
  padding: 8px 10px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  background: #fff;
}
.rc-counts {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted, #50665e);
  align-self: center;
  white-space: nowrap;
}
.rc-counts strong {
  color: #173c32;
  font-size: 15px;
}
.rc-locate-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
  background: #f4f7f3;
  border: 1px dashed #9eafa4;
  border-radius: 10px;
  padding: 12px 14px;
  margin: 4px 0 14px;
}
.rc-locate-input {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted, #50665e);
  flex: 1 1 320px;
}
.rc-locate-input input {
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  font: inherit;
  width: 100%;
}
.rc-locate-result {
  font-size: 12.5px;
  line-height: 1.5;
  color: #175849;
  flex: 2 1 320px;
}
.rc-locate-bad {
  color: #b42318;
}
.rc-banner {
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 13px;
  margin: 8px 0;
}
.rc-notice {
  background: #e8f3ec;
  border: 1px solid #b9d8c4;
  color: #1d5c3f;
}
.rc-table-scroll {
  margin-bottom: 10px;
}
.rc-table td,
.rc-table th {
  vertical-align: middle;
}
.rc-id-cell {
  font-family: 'IBM Plex Mono', monospace;
  color: var(--muted, #50665e);
}
.rc-model-tag {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  background: #e6ede7;
  color: #344e40;
  font-weight: 700;
  font-size: 12px;
}
.rc-conf {
  font-family: 'IBM Plex Mono', monospace;
  white-space: nowrap;
}
.rc-conf-low {
  color: #b45309;
  font-weight: 700;
}
.rc-conf small,
.rc-muted {
  color: var(--muted, #50665e);
  font-size: 11.5px;
}
.rc-badge {
  display: inline-block;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
}
.rc-badge-open {
  background: #fef3c7;
  color: #92400e;
}
.rc-badge-held {
  background: #e0e7ff;
  color: #3730a3;
}
.rc-badge-done {
  background: #dcfce7;
  color: #166534;
}
.rc-badge-released {
  background: #e5e7eb;
  color: #4b5563;
}
.rc-focus-flag {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 7px;
  border-radius: 999px;
  background: #175849;
  color: #fff;
  font-size: 11px;
}
.rc-focused-row {
  background: #fff8e6 !important;
  box-shadow: inset 4px 0 0 #ab6e29;
}
.rc-ticket-no,
.rc-token-line code,
.rc-ticket-dl code {
  font-family: 'IBM Plex Mono', monospace;
  font-size: 12px;
  background: #f1f5f2;
  padding: 1px 6px;
  border-radius: 4px;
  word-break: break-all;
}
.rc-row-actions {
  min-width: 150px;
}
.rc-claim-btn {
  min-height: 34px;
  padding: 4px 14px;
}
.rc-complete-row {
  min-height: 34px;
  padding: 4px 12px;
}
.rc-taken-text {
  display: block;
  font-size: 12px;
  color: var(--muted, #50665e);
  margin-bottom: 4px;
}
.rc-locate-link {
  font-size: 12px;
  margin-top: 4px;
}
.rc-pager {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 6px 0 4px;
}
.rc-page-info {
  font-size: 13px;
  color: var(--muted, #50665e);
}
.rc-size-label {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted, #50665e);
  display: flex;
  align-items: center;
  gap: 6px;
}
.rc-size-label select {
  padding: 4px 6px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  font: inherit;
}
.rc-ticket-card {
  margin: 16px 0;
  border: 1.5px solid #175849;
  border-radius: 12px;
  background: linear-gradient(180deg, #f3f8f4 0%, #fff 60%);
  padding: 16px 18px;
}
.rc-ticket-card-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}
.rc-ticket-card-head h4 {
  margin: 0;
  color: #173c32;
}
.rc-ticket-dl {
  display: grid;
  grid-template-columns: 110px 1fr;
  gap: 8px 12px;
  margin: 0 0 12px;
  font-size: 13px;
}
.rc-ticket-dl dt {
  color: var(--muted, #50665e);
}
.rc-ticket-dl dd {
  margin: 0;
  line-height: 1.6;
  word-break: break-all;
}
.rc-token-line {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.rc-mine {
  margin-top: 18px;
}
.rc-mine-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 8px;
}
.rc-mine-head h4 {
  margin: 0;
  font-size: 16px;
  color: #173c32;
}
.rc-modal-hint {
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--muted, #50665e);
  background: #f4f7f3;
  border-radius: 8px;
  padding: 8px 12px;
}
.rc-complete-modal {
  width: min(640px, 100%);
}
.rc-form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.rc-complete-modal textarea {
  width: 100%;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px;
  font: inherit;
  resize: vertical;
}
.rc-complete-modal em {
  color: #b42318;
  font-style: normal;
}
@media (max-width: 720px) {
  .review-claim-panel {
    padding: 12px;
  }
  .rc-counts {
    margin-left: 0;
    width: 100%;
  }
  .rc-form-grid {
    grid-template-columns: 1fr;
  }
  .rc-ticket-dl {
    grid-template-columns: 90px 1fr;
  }
}
</style>
