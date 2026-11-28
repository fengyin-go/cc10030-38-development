<template>
  <section class="page handover-page" data-testid="handover-view">
    <header class="page-head">
      <div>
        <h2>替班视图</h2>
        <p class="page-desc">
          核对演练当天的交接区间与船员证书：左边是证书覆盖实际班次、可以直接替班的人，
          右边是证书待核验或覆盖不到、仍需查证的人。替班必须凭办理凭证提交与确认。
        </p>
      </div>
      <div class="page-actions">
        <label class="date-field">
          <span>演练日期</span>
          <input v-model="date" data-testid="handover-date" type="date" @change="reload" />
        </label>
        <button class="btn" data-testid="handover-refresh" type="button" @click="reload">刷新名单</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">可替班人次</span>
        <strong class="stat-value" data-testid="stat-eligible">{{ view?.summary.eligible ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">仍待查证人次</span>
        <strong class="stat-value" data-testid="stat-pending">{{ view?.summary.pending ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已确认替班</span>
        <strong class="stat-value">{{ view?.summary.confirmed ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已办理交接</span>
        <strong class="stat-value">{{ view?.summary.handed ?? 0 }}</strong>
      </article>
    </div>

    <p v-if="errorMessage" class="error-text" data-testid="handover-error">{{ errorMessage }}</p>
    <p v-if="noticeMessage" class="notice-text" data-testid="handover-notice">{{ noticeMessage }}</p>

    <section v-for="block in view?.positions ?? []" :key="block.position" class="position-block">
      <h3 class="section-title">{{ block.position }}岗位</h3>

      <table class="data-table shift-table">
        <thead>
          <tr>
            <th>班次</th>
            <th>交接区间</th>
            <th>原班人员</th>
            <th>原班交接资格</th>
            <th>替班人</th>
            <th>申请状态</th>
            <th>办理凭证</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="shift in block.shifts" :key="`${shift.id}-${shift.shift_type}`" :data-testid="`shift-${shift.shift_type}`">
            <td>{{ shift.shift_type || '—' }}</td>
            <td>{{ shift.start }} 至 {{ shift.end }}</td>
            <td>{{ shift.original || '—' }}</td>
            <td>
              <span :class="shift.original_eligible ? 'tag ok' : 'tag muted'">
                {{ shift.original_status }}
              </span>
            </td>
            <td>{{ shift.substitute || '—' }}</td>
            <td>{{ shift.application_status || '—' }}</td>
            <td>{{ shift.voucher || '—' }}</td>
          </tr>
          <tr v-if="!block.shifts.length">
            <td colspan="7" class="empty-state">该岗位当天没有排班</td>
          </tr>
        </tbody>
      </table>

      <div class="candidate-grid">
        <article class="candidate-panel eligible">
          <header>
            <h4>可以替班</h4>
            <span class="panel-hint">证书岗位相符、有效期覆盖交接区间</span>
          </header>
          <ul class="candidate-list">
            <li v-for="item in block.eligible" :key="item.crew + item.cert" :data-testid="`eligible-${block.position}-${item.crew}`">
              <div class="candidate-head">
                <strong>{{ item.crew }}</strong>
                <span class="tag ok">可接 {{ item.covers.join('、') }}</span>
              </div>
              <p class="candidate-meta">
                证书 {{ item.cert }} · 有效期至 {{ item.expiry || '—' }} · {{ item.cert_result }}
              </p>
              <p v-if="item.reserved_for" class="candidate-meta">
                按先前申请留给{{ item.reserved_for }}（{{ item.reservation_voucher }}）
              </p>
              <p v-if="item.pending_shifts?.length" class="candidate-meta muted">
                <span v-for="gap in item.pending_shifts" :key="gap.shift">{{ gap.reason }}</span>
              </p>
              <button
                class="link"
                type="button"
                :data-testid="`submit-${block.position}-${item.crew}`"
                @click="openApply(block.position, item)"
              >
                据该证书提交替班
              </button>
            </li>
            <li v-if="!block.eligible.length" class="empty-state">暂无证书完整覆盖的人选</li>
          </ul>
        </article>

        <article class="candidate-panel pending">
          <header>
            <h4>仍待查证</h4>
            <span class="panel-hint">证书待核验、岗位不符或有效期覆盖不到</span>
          </header>
          <ul class="candidate-list">
            <li v-for="item in block.pending" :key="item.crew + item.cert" :data-testid="`pending-${block.position}-${item.crew}`">
              <div class="candidate-head">
                <strong>{{ item.crew }}</strong>
                <span class="tag warn">待查证</span>
              </div>
              <p class="candidate-meta">证书 {{ item.cert }} · {{ item.cert_result }} · 有效期至 {{ item.expiry || '—' }}</p>
              <p class="candidate-meta muted" :data-testid="`reason-${block.position}-${item.crew}`">{{ item.reason }}</p>
            </li>
            <li v-if="!block.pending.length" class="empty-state">没有待查证的人选</li>
          </ul>
        </article>
      </div>
    </section>

    <section class="application-block">
      <h3 class="section-title">换班申请</h3>
      <table class="data-table">
        <thead>
          <tr>
            <th>申请</th>
            <th>来源</th>
            <th>班次</th>
            <th>船员 / 岗位</th>
            <th>交接区间</th>
            <th>原班人员</th>
            <th>凭证</th>
            <th>证书</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="app in view?.applications ?? []" :key="app.id" :data-testid="`application-${app.id}`" :data-status="app.status">
            <td>{{ app.id }}</td>
            <td>{{ app.source }}</td>
            <td>{{ app.shift_type }}</td>
            <td>{{ app.crew }} / {{ app.position }}</td>
            <td>{{ app.start }} 至 {{ app.end }}</td>
            <td>
              {{ app.original || '—' }}
              <span :class="app.original_eligible ? 'tag ok' : 'tag muted'">
                {{ app.original_eligible ? '保有资格' : '已交接' }}
              </span>
            </td>
            <td>{{ app.voucher }}</td>
            <td>{{ app.cert }}<br /><small>{{ app.cert_result }}</small></td>
            <td>
              {{ app.status }}
              <br /><small class="muted">{{ app.status_note }}</small>
            </td>
            <td class="row-actions">
              <button class="link" type="button" :data-testid="`certify-${app.id}`" @click="act('核验证书', app.id)">核验证书</button>
              <button class="link" type="button" :data-testid="`confirm-${app.id}`" @click="act('确认替班', app.id)">确认替班</button>
              <button class="link" type="button" :data-testid="`withdraw-${app.id}`" @click="act('撤回替班', app.id)">撤回替班</button>
              <button class="link" type="button" :data-testid="`handover-${app.id}`" @click="act('办理交接', app.id)">办理交接</button>
            </td>
          </tr>
          <tr v-if="!(view?.applications ?? []).length">
            <td colspan="10" class="empty-state">还没有换班申请，先从上方的可替班人选登记短班申请</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="audit-block">
      <h3 class="section-title">交接追溯</h3>
      <form class="filter-bar" @submit.prevent="runAudit">
        <label class="filter-item">
          <span>船员姓名</span>
          <input v-model="auditCrew" data-testid="audit-crew" placeholder="如：张岚" />
        </label>
        <button class="btn" data-testid="audit-submit" type="submit">查询</button>
      </form>
      <div v-if="audit" class="audit-result" data-testid="audit-result">
        <p class="audit-resolution" data-testid="audit-resolution">
          结论：{{ audit.resolution }}
        </p>
        <table class="data-table">
          <thead>
            <tr>
              <th>申请</th>
              <th>班次</th>
              <th>交接区间</th>
              <th>原班人员</th>
              <th>证书覆盖</th>
              <th>凭证</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in audit.evidence" :key="item.application_id">
              <td>{{ item.application_id }}</td>
              <td>{{ item.shift_type }}</td>
              <td>{{ item.start }} 至 {{ item.end }}</td>
              <td>
                {{ item.original }}
                <span :class="item.original_eligible ? 'tag ok' : 'tag muted'">
                  {{ item.original_eligible ? '保有资格' : '已交接' }}
                </span>
              </td>
              <td>{{ item.cert_coverage }} / {{ item.cert_result }}</td>
              <td>{{ item.voucher }}</td>
              <td>{{ item.status }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="report-block">
      <h3 class="section-title">凭凭证报交接</h3>
      <form class="filter-bar" @submit.prevent="submitReport">
        <label class="filter-item">
          <span>替班办理凭证</span>
          <input v-model="reportVoucher" data-testid="report-voucher" placeholder="如：TP-20261120-001" />
        </label>
        <label class="filter-item">
          <span>报交接人</span>
          <input v-model="reportCrew" data-testid="report-crew" placeholder="如：李强" />
        </label>
        <button class="btn" data-testid="report-submit" type="submit">报交接</button>
      </form>
      <p class="panel-hint">已撤回的凭证即使由原班人员拿来报交接也会被拒绝。</p>
    </section>

    <div v-if="applyOpen" class="modal-backdrop" data-testid="apply-modal">
      <form class="modal" @submit.prevent="submitApply">
        <h3>登记换班申请</h3>
        <label v-for="field in applyFields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input
            v-model="applyValues[field]"
            :data-testid="`apply-${field}`"
            :required="!optionalFields.includes(field)"
          />
        </label>
        <p class="panel-hint">凭证编号留空时系统自动生成，并与所选证书核验结果绑定。</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="applyOpen = false">取消</button>
          <button class="btn primary" data-testid="apply-submit" type="submit" :disabled="submitting">
            {{ submitting ? '提交中…' : '提交申请' }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  certifyHandover,
  completeHandover,
  confirmHandover,
  applyWithVoucher,
  loadHandoverAudit,
  loadHandoverView,
  reportHandover,
  withdrawHandover,
} from '@/api/backend-service'
import type { HandoverAudit, HandoverCandidate, HandoverView } from '@/api/backend-service'

const date = ref('2026-11-20')
const view = ref<HandoverView | null>(null)
const audit = ref<HandoverAudit | null>(null)
const auditCrew = ref('张岚')
const reportVoucher = ref('')
const reportCrew = ref('')
const errorMessage = ref('')
const noticeMessage = ref('')
const applyOpen = ref(false)
const submitting = ref(false)
const applyValues = ref<Record<string, string>>({})

const applyFields = [
  '申请来源', '班次类型', '船员姓名', '岗位', '交接开始', '交接结束',
  '原班人员', '所属航次', '证书编号', '凭证编号',
]
const optionalFields = ['原班人员', '所属航次', '凭证编号']

function describe(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback
}

async function reload() {
  errorMessage.value = ''
  try {
    view.value = await loadHandoverView(date.value)
  } catch (error) {
    errorMessage.value = describe(error, '换班名单读取失败')
  }
}

function openApply(position: string, candidate: HandoverCandidate) {
  const shift = view.value?.positions
    .find((block) => block.position === position)
    ?.shifts.find((item) => candidate.covers.includes(item.shift_type))
  applyValues.value = {
    申请来源: '内部申请',
    班次类型: shift?.shift_type ?? '',
    船员姓名: candidate.crew,
    岗位: position,
    交接开始: shift?.start ?? '',
    交接结束: shift?.end ?? '',
    原班人员: shift?.original ?? '',
    所属航次: shift?.voyage ?? '',
    证书编号: candidate.certs?.[0] ?? candidate.cert,
    凭证编号: '',
  }
  errorMessage.value = ''
  noticeMessage.value = ''
  applyOpen.value = true
}

async function submitApply() {
  submitting.value = true
  errorMessage.value = ''
  try {
    const values = Object.fromEntries(
      Object.entries(applyValues.value).filter(([key, value]) => value || !optionalFields.includes(key)),
    )
    const result = await applyWithVoucher(values)
    if (!result.ok) throw new Error(result.message)
    applyOpen.value = false
    noticeMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = describe(error, '换班申请提交失败')
  } finally {
    submitting.value = false
  }
}

async function act(action: string, id: number) {
  errorMessage.value = ''
  noticeMessage.value = ''
  try {
    const result =
      action === '核验证书' ? await certifyHandover(id)
      : action === '确认替班' ? await confirmHandover(id)
      : action === '撤回替班' ? await withdrawHandover(id)
      : await completeHandover(id)
    if (!result.ok) throw new Error(result.message)
    noticeMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = describe(error, `操作「${action}」失败`)
  }
}

async function submitReport() {
  errorMessage.value = ''
  noticeMessage.value = ''
  try {
    const result = await reportHandover(reportVoucher.value.trim(), reportCrew.value.trim() || undefined)
    if (!result.ok) throw new Error(result.message)
    noticeMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = describe(error, '报交接失败')
  }
}

async function runAudit() {
  errorMessage.value = ''
  try {
    audit.value = await loadHandoverAudit(auditCrew.value.trim(), date.value)
  } catch (error) {
    errorMessage.value = describe(error, '换班追溯读取失败')
  }
}

onMounted(async () => {
  await reload()
  await runAudit()
})
</script>
