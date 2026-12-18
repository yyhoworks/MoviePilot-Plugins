<template>
  <div class="qba-page">
    <!-- Fixed Dialog Header -->
    <header class="qba-topbar">
      <div class="qba-brand-block">
        <div class="qba-brand-mark">QB</div>
        <div>
          <div class="qba-brand-title">
            QB 任务管家
            <span class="qba-ver-pill">v{{ status.version }}</span>
            <span v-if="status.dry_run" class="qba-badge qba-badge-amber">演练模式</span>
          </div>
          <div class="qba-status-line">
            <span class="qba-dot-live" :class="{ 'is-off': !status.enabled }"></span>
            <span>
              {{ status.enabled ? '运行中' : '未启用' }} · {{ status.cron || '*/15 * * * *' }} ·
              上次巡检：{{ status.last_run?.time || '暂无' }}
              <template v-if="status.last_run?.summary">（{{ status.last_run.summary }}）</template>
            </span>
          </div>
        </div>
      </div>
      <div class="qba-topbar-actions">
        <button
          type="button"
          class="qba-btn qba-btn-sm"
          :disabled="busyAction !== ''"
          @click="refreshSiteCache"
        >
          {{ busyAction === 'refresh' ? '核验中...' : '核验站方 H&R' }}
        </button>
        <button
          type="button"
          class="qba-btn qba-btn-sm"
          :disabled="busyAction !== ''"
          @click="runDryPreview"
        >
          {{ busyAction === 'dry' ? '演练中...' : '模拟演练' }}
        </button>
        <button
          type="button"
          class="qba-btn qba-btn-sm qba-btn-primary"
          :disabled="busyAction !== ''"
          @click="runCleanNow"
        >
          {{ busyAction === 'run' ? '清理中...' : '立即清理' }}
        </button>
        <button type="button" class="qba-icon-close" title="关闭" aria-label="关闭" @click="emit('close')">✕</button>
      </div>
    </header>

    <!-- Scrollable Main Body -->
    <div class="qba-body">
      <div class="qba-shell">
        <!-- Tabs & Safety Pill -->
        <div class="qba-tabs-bar">
          <nav class="qba-segmented" role="tablist">
            <button
              type="button"
              class="qba-seg-btn"
              :class="{ active: activeTab === 'overview' }"
              @click="activeTab = 'overview'"
            >
              监控总览
            </button>
            <button
              type="button"
              class="qba-seg-btn"
              :class="{ active: activeTab === 'hr' }"
              @click="activeTab = 'hr'"
            >
              H&amp;R 与站点规则
            </button>
            <button
              type="button"
              class="qba-seg-btn"
              :class="{ active: activeTab === 'cleanup' }"
              @click="activeTab = 'cleanup'"
            >
              基础清理与标签
            </button>
          </nav>
          <div class="qba-safety-pill">安全边界：仅删 qB 任务 · 绝不删本地源文件</div>
        </div>

      <!-- Alerts -->
      <div v-if="errorMsg" class="qba-alert qba-alert-danger">
        <span>{{ errorMsg }}</span>
        <button type="button" class="qba-alert-close" @click="errorMsg = ''">✕</button>
      </div>
      <div v-if="status.warnings?.length" class="qba-alert qba-alert-warn">
        <span>配置提示：{{ status.warnings.join('；') }}</span>
      </div>

      <!-- TAB 1: Overview -->
      <section v-show="activeTab === 'overview'" class="qba-panel">
        <div class="qba-kpi-grid">
          <article class="qba-kpi">
            <div class="qba-kpi-label">H&amp;R 保护中</div>
            <div class="qba-kpi-val is-warn">{{ status.stats.protected_total }}</div>
            <div class="qba-kpi-sub">
              做种考核 {{ status.stats.seeding_count }} · 站方拦截 {{ status.stats.site_blocked_count }} · 待清 {{ status.stats.ready_count }}
            </div>
          </article>
          <article class="qba-kpi">
            <div class="qba-kpi-label">近期自动清理</div>
            <div class="qba-kpi-val is-ok">{{ status.stats.recent_cleaned_count }}</div>
            <div class="qba-kpi-sub">保留最近 50 条真实清理记录</div>
          </article>
          <article class="qba-kpi">
            <div class="qba-kpi-label">详情页核验站点</div>
            <div class="qba-kpi-val">{{ status.stats.verify_site_count }}</div>
            <div class="qba-kpi-sub">
              {{ status.hr_detail_verify_enabled ? '入库查 1 次详情页 · 异常保守保护' : '详情页核验未开启' }}
            </div>
          </article>
          <article class="qba-kpi">
            <div class="qba-kpi-label">上次清孤儿标签</div>
            <div class="qba-kpi-val">{{ status.stats.last_unused_tags_removed }}</div>
            <div class="qba-kpi-sub">
              {{ status.clean_unused_tags ? '自动保护内置与豁免/H&R 标签' : '孤儿空标签清理未开启' }}
            </div>
          </article>
        </div>

        <!-- H&R Protection Queue -->
        <section class="qba-card">
          <div class="qba-card-head">
            <div>
              <h2 class="qba-card-title">H&amp;R 做种保护队列</h2>
              <p class="qba-card-desc">
                实时展示真实累计做种进度（含 {{ status.hr_buffer_hours }} 小时缓冲）与站方核验状态；点击行可展开判定说明
              </p>
            </div>
            <div class="qba-filter-row">
              <button
                v-for="f in filterOptions"
                :key="f.key"
                type="button"
                class="qba-pill"
                :class="{ active: statusFilter === f.key }"
                @click="statusFilter = f.key"
              >
                {{ f.label }} ({{ f.count }})
              </button>
            </div>
          </div>

          <div v-if="filteredWatchlist.length" class="qba-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>任务名称</th>
                  <th>站点 / 识别来源</th>
                  <th>做种进度</th>
                  <th>分享率</th>
                  <th>当前状态</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="(item, idx) in filteredWatchlist" :key="rowKey(item, idx)">
                  <tr class="qba-clickable" @click="toggleExpand(rowKey(item, idx))">
                    <td>
                      <div class="qba-t-name">{{ item.name }}</div>
                      <div class="qba-t-meta">{{ item.rule || 'H&R 考核' }} · 点击查看判定说明</div>
                    </td>
                    <td>
                      <div class="qba-strong">{{ item.site || '未知站点' }}</div>
                      <div class="qba-t-meta">{{ item.source || 'H&R' }}</div>
                    </td>
                    <td class="qba-prog-cell">
                      <div class="qba-prog-top">
                        <span>{{ item.progress_text || '-' }}</span>
                        <span>{{ item.progress_pct ?? 0 }}%</span>
                      </div>
                      <div class="qba-prog-track">
                        <div
                          class="qba-prog-fill"
                          :class="progressTone(item)"
                          :style="{ width: `${item.progress_pct ?? 0}%` }"
                        ></div>
                      </div>
                    </td>
                    <td class="qba-num">{{ item.ratio_text || '-' }}</td>
                    <td>
                      <span class="qba-badge" :class="badgeClass(item)">{{ item.status_label }}</span>
                    </td>
                  </tr>
                  <tr v-if="expandedKey === rowKey(item, idx)" class="qba-detail-row">
                    <td colspan="5">
                      <div class="qba-reason-box">
                        <strong>判定说明：</strong>{{ item.reason || '按当前 H&R 规则安全保护中' }}
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <div v-else class="qba-empty-box">
            {{ status.watchlist.total ? '当前筛选条件下没有匹配任务。' : '当前无保护中的 H&R 任务。' }}
          </div>
        </section>

        <!-- Recent Clean History -->
        <section class="qba-card">
          <div class="qba-card-head">
            <div>
              <h2 class="qba-card-title">最近自动清理记录</h2>
              <p class="qba-card-desc">仅记录真实移除的 qB 任务摘要（所有本地媒体文件与硬链接完好保留）</p>
            </div>
            <span class="qba-badge qba-badge-gray">共 {{ status.clean_history.length }} 条</span>
          </div>
          <div v-if="status.clean_history.length" class="qba-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>时间</th>
                  <th>任务名称</th>
                  <th>站点</th>
                  <th>放行原因</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(entry, idx) in status.clean_history" :key="entry.time + entry.name + idx">
                  <td class="qba-num qba-muted">{{ entry.time }}</td>
                  <td class="qba-t-name">{{ entry.name }}</td>
                  <td>{{ entry.site || '未知站点' }}</td>
                  <td>
                    <span class="qba-badge" :class="entry.is_hr ? 'qba-badge-blue' : 'qba-badge-green'">
                      {{ entry.reason }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="qba-empty-box">
            暂无清理记录（演练模式不写入历史，下次真实自动清理后将在此展示）。
          </div>
        </section>
      </section>

      <!-- TAB 2 & TAB 3: Embedded Config (single kept instance so unsaved edits persist across tab switches) -->
      <section v-show="activeTab !== 'overview'" class="qba-panel">
        <Config
          embedded
          :section="activeTab === 'cleanup' ? 'cleanup' : 'hr'"
          :api="props.api"
          :initial-config="effectiveConfig"
          :sites="status.sites"
          :downloaders="status.downloaders"
          @save="handleConfigSaved"
        />
      </section>
      </div>
    </div>

    <!-- Dry-Run Preview Modal -->
    <div v-if="previewDialog" class="qba-modal-mask" @click.self="previewDialog = false">
      <div class="qba-modal">
        <div class="qba-modal-head">
          <strong>模拟演练结果预览（未修改 qB）</strong>
          <button type="button" class="qba-alert-close" @click="previewDialog = false">✕</button>
        </div>
        <div class="qba-modal-body">
          <div class="qba-preview-summary">{{ previewResult.summary || '演练完成' }}</div>
          <div v-if="previewResult.candidates.length" class="qba-preview-list">
            <div v-for="(cand, i) in previewResult.candidates" :key="cand.name + i" class="qba-preview-item">
              <div class="qba-strong">{{ cand.name }}</div>
              <div class="qba-t-meta">
                {{ cand.downloader }} · {{ cand.site }} · {{ cand.is_hr ? 'H&R 满期达标' : '非 H&R 普通任务' }} · {{ cand.reason }}
              </div>
            </div>
          </div>
          <div v-else class="qba-empty-box" style="margin-top: 10px;">
            本轮没有可删除候选任务，所有未满期或受保护任务均安全保留。
          </div>
        </div>
        <div class="qba-modal-foot">
          <button type="button" class="qba-btn qba-btn-sm" @click="previewDialog = false">关闭</button>
        </div>
      </div>
    </div>

    <!-- Toast -->
    <div class="qba-toast" :class="{ show: Boolean(toastMsg) }">{{ toastMsg }}</div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import Config from './Config.vue'
import { fetchPluginStatus, postPluginAction, readPluginConfig } from './api_helpers.js'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  initialConfig: { type: Object, default: () => ({}) },
  config: { type: Object, default: () => ({}) },
  version: { type: String, default: '1.4.2' },
})

const emit = defineEmits(['save', 'close', 'switch', 'layout'])

const activeTab = ref('overview')
const statusFilter = ref('all')
const expandedKey = ref('')
const busyAction = ref('')
const errorMsg = ref('')
const toastMsg = ref('')
const savedConfig = ref(null)
const previewDialog = ref(false)
const previewResult = reactive({ summary: '', candidates: [] })

const status = reactive({
  version: props.version || '1.4.0',
  enabled: false,
  dry_run: false,
  cron: '*/15 * * * *',
  hr_buffer_hours: 6,
  hr_detail_verify_enabled: false,
  clean_unused_tags: false,
  warnings: [],
  last_run: {},
  watchlist: { total: 0, items: [] },
  clean_history: [],
  stats: {
    protected_total: 0,
    seeding_count: 0,
    site_blocked_count: 0,
    ready_count: 0,
    error_count: 0,
    recent_cleaned_count: 0,
    verify_site_count: 0,
    last_unused_tags_removed: 0,
  },
  downloaders: [],
  sites: [],
})

const effectiveConfig = computed(() => {
  if (savedConfig.value && Object.keys(savedConfig.value).length) return savedConfig.value
  if (props.initialConfig && Object.keys(props.initialConfig).length) return props.initialConfig
  return props.config || {}
})

const filterOptions = computed(() => {
  const items = status.watchlist.items || []
  return [
    { key: 'all', label: '全部', count: items.length },
    { key: 'seeding', label: '做种中', count: items.filter(i => ['seeding', 'downloading', 'disabled'].includes(i.status_key)).length },
    { key: 'site_block', label: '站方拦截', count: items.filter(i => i.status_key === 'site_block').length },
    { key: 'ready', label: '已达标待清', count: items.filter(i => i.status_key === 'ready').length },
    { key: 'error', label: '异常保护', count: items.filter(i => i.status_key === 'error').length },
  ]
})

const filteredWatchlist = computed(() => {
  const items = status.watchlist.items || []
  if (statusFilter.value === 'all') return items
  if (statusFilter.value === 'seeding') {
    return items.filter(i => ['seeding', 'downloading', 'disabled'].includes(i.status_key))
  }
  return items.filter(i => i.status_key === statusFilter.value)
})

let toastTimer = null
function showToast(msg) {
  toastMsg.value = msg
  clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toastMsg.value = ''
  }, 2800)
}

function rowKey(item, idx) {
  return `${item.site || ''}::${item.name || ''}::${item.source || ''}::${idx}`
}

function toggleExpand(key) {
  expandedKey.value = expandedKey.value === key ? '' : key
}

watch(statusFilter, () => {
  expandedKey.value = ''
})

function progressTone(item) {
  if (item.status_key === 'ready') return 'is-done'
  if (item.status_key === 'site_block' || item.status_key === 'error') return 'is-warn'
  return ''
}

function badgeClass(item) {
  if (item.status_color === 'success' || item.status_key === 'ready') return 'qba-badge-green'
  if (item.status_color === 'error' || item.status_key === 'site_block' || item.status_key === 'error') return 'qba-badge-red'
  if (item.status_color === 'info') return 'qba-badge-blue'
  return 'qba-badge-amber'
}

function applyStatus(data = {}) {
  status.version = data.version || status.version
  status.enabled = Boolean(data.enabled)
  status.dry_run = Boolean(data.dry_run)
  status.cron = data.cron || '*/15 * * * *'
  status.hr_buffer_hours = data.hr_buffer_hours ?? 6
  status.hr_detail_verify_enabled = Boolean(data.hr_detail_verify_enabled)
  status.clean_unused_tags = Boolean(data.clean_unused_tags)
  status.warnings = Array.isArray(data.warnings) ? data.warnings : []
  status.last_run = data.last_run || {}
  status.watchlist = data.watchlist || { total: 0, items: [] }
  status.clean_history = Array.isArray(data.clean_history) ? data.clean_history : []
  status.stats = { ...status.stats, ...(data.stats || {}) }
  status.downloaders = Array.isArray(data.downloaders) ? data.downloaders : []
  status.sites = Array.isArray(data.sites) ? data.sites : []
}

async function loadStatus() {
  if (!props.api?.get) return
  try {
    const data = await fetchPluginStatus(props.api)
    applyStatus(data)
    errorMsg.value = ''
  } catch (err) {
    errorMsg.value = err?.message || '读取插件状态失败'
  }
}

async function loadConfig() {
  if (!props.api?.get) return
  try {
    savedConfig.value = { ...(await readPluginConfig(props.api)) }
  } catch (err) {
    errorMsg.value = err?.message || '读取插件配置失败'
  }
}

async function runDryPreview() {
  if (busyAction.value) return
  busyAction.value = 'dry'
  errorMsg.value = ''
  try {
    const res = await postPluginAction(props.api, 'dry_run')
    previewResult.summary = res?.data?.summary || res?.msg || ''
    previewResult.candidates = Array.isArray(res?.data?.candidates) ? res.data.candidates : []
    previewDialog.value = true
    await loadStatus()
  } catch (err) {
    errorMsg.value = err?.message || '模拟演练失败'
  } finally {
    busyAction.value = ''
  }
}

async function runCleanNow() {
  if (busyAction.value) return
  busyAction.value = 'run'
  errorMsg.value = ''
  try {
    const res = await postPluginAction(props.api, 'run_now')
    showToast(res?.msg || '清理任务已完成')
    await loadStatus()
  } catch (err) {
    errorMsg.value = err?.message || '执行清理失败'
  } finally {
    busyAction.value = ''
  }
}

async function refreshSiteCache() {
  if (busyAction.value) return
  busyAction.value = 'refresh'
  errorMsg.value = ''
  try {
    const res = await postPluginAction(props.api, 'refresh_site_cache')
    showToast(res?.msg || '站方 H&R 状态已刷新')
    await loadStatus()
  } catch (err) {
    errorMsg.value = err?.message || '刷新站方核验失败'
  } finally {
    busyAction.value = ''
  }
}

function handleConfigSaved(persisted) {
  if (persisted && typeof persisted === 'object') {
    savedConfig.value = { ...persisted }
  }
  emit('save', persisted)
  showToast('配置已保存并热重载生效')
  loadStatus()
}

let pollTimer = null
onMounted(async () => {
  emit('layout', { maxWidth: '68rem' })
  await Promise.all([loadConfig(), loadStatus()])
  pollTimer = window.setInterval(loadStatus, 15000)
})

onUnmounted(() => {
  if (pollTimer !== null) window.clearInterval(pollTimer)
  clearTimeout(toastTimer)
})
</script>

<style scoped>
.qba-page {
  --qba-bg: rgb(var(--v-theme-background, 244, 245, 250));
  --qba-surface: rgb(var(--v-theme-surface, 255, 255, 255));
  --qba-surface-sub: rgba(var(--v-theme-on-surface, 17, 24, 39), 0.04);
  --qba-surface-hover: rgba(var(--v-theme-on-surface, 17, 24, 39), 0.07);
  --qba-border: rgba(var(--v-border-color, 148, 163, 184), var(--v-border-opacity, 0.16));
  --qba-border-strong: rgba(var(--v-theme-on-surface, 17, 24, 39), 0.2);
  --qba-ink: rgba(var(--v-theme-on-surface, 17, 24, 39), var(--v-high-emphasis-opacity, 0.92));
  --qba-ink-2: rgba(var(--v-theme-on-surface, 17, 24, 39), var(--v-medium-emphasis-opacity, 0.68));
  --qba-ink-3: rgba(var(--v-theme-on-surface, 17, 24, 39), 0.52);
  --qba-primary: rgb(var(--v-theme-primary, 141, 81, 249));
  --qba-on-primary: rgb(var(--v-theme-on-primary, 255, 255, 255));
  --qba-primary-soft: rgba(var(--v-theme-primary, 141, 81, 249), 0.12);
  --qba-primary-border: rgba(var(--v-theme-primary, 141, 81, 249), 0.38);
  --qba-success: rgb(var(--v-theme-success, 5, 150, 105));
  --qba-success-soft: rgba(var(--v-theme-success, 5, 150, 105), 0.13);
  --qba-warn: rgb(var(--v-theme-warning, 217, 119, 6));
  --qba-warn-soft: rgba(var(--v-theme-warning, 217, 119, 6), 0.14);
  --qba-danger: rgb(var(--v-theme-error, 220, 38, 38));
  --qba-danger-soft: rgba(var(--v-theme-error, 220, 38, 38), 0.14);
  --qba-seg-bg: rgba(var(--v-theme-on-surface, 17, 24, 39), 0.06);
  --qba-shadow: 0 2px 8px rgba(0, 0, 0, 0.05);
  display: flex;
  flex-direction: column;
  width: 100%;
  max-height: 86vh;
  background: var(--qba-surface);
  border: 1px solid var(--qba-border);
  border-radius: 14px;
  overflow: hidden;
  color: var(--qba-ink);
  font-family: inherit;
  line-height: 1.5;
}

:global(.v-theme--dark) .qba-page {
  --qba-surface-sub: rgba(var(--v-theme-on-surface, 231, 227, 252), 0.05);
  --qba-surface-hover: rgba(var(--v-theme-on-surface, 231, 227, 252), 0.09);
  --qba-shadow: 0 2px 10px rgba(0, 0, 0, 0.22);
}

.qba-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  background: var(--qba-bg);
  padding: 14px 18px 20px;
}

.qba-shell { width: 100%; display: flex; flex-direction: column; gap: 12px; }

.qba-topbar {
  background: var(--qba-surface); border-bottom: 1px solid var(--qba-border);
  padding: 12px 18px; flex-shrink: 0;
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
}
.qba-brand-block { display: flex; align-items: center; gap: 11px; min-width: 0; }
.qba-brand-mark {
  width: 34px; height: 34px; border-radius: 9px; background: var(--qba-primary); color: var(--qba-on-primary);
  display: grid; place-items: center; font-weight: 700; font-size: 13.5px; flex-shrink: 0;
}
.qba-brand-title { font-size: 15px; font-weight: 650; display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.qba-ver-pill {
  font-size: 10.5px; font-weight: 600; color: var(--qba-ink-2); background: var(--qba-surface-sub);
  border: 1px solid var(--qba-border); padding: 1px 7px; border-radius: 999px;
}
.qba-status-line { font-size: 12px; color: var(--qba-ink-3); display: flex; align-items: center; gap: 6px; margin-top: 1px; }
.qba-dot-live {
  width: 7px; height: 7px; border-radius: 50%; background: var(--qba-success); flex-shrink: 0;
  box-shadow: 0 0 0 3px var(--qba-success-soft);
}
.qba-dot-live.is-off { background: var(--qba-ink-3); box-shadow: none; }
.qba-topbar-actions { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.qba-icon-close {
  width: 30px; height: 30px; border-radius: 8px; border: 1px solid transparent;
  background: transparent; color: var(--qba-ink-2); cursor: pointer; font-size: 14px;
  display: grid; place-items: center; transition: 0.14s; margin-left: 2px;
}
.qba-icon-close:hover { background: var(--qba-surface-hover); color: var(--qba-ink); }

.qba-btn {
  border: 1px solid var(--qba-border-strong); background: var(--qba-surface); color: var(--qba-ink);
  font: inherit; font-size: 13px; font-weight: 500; padding: 7px 13px; border-radius: 8px; cursor: pointer;
  transition: 0.15s;
}
.qba-btn:hover:not(:disabled) { background: var(--qba-surface-hover); }
.qba-btn:disabled { opacity: 0.55; cursor: not-allowed; }
.qba-btn-sm { padding: 5px 11px; font-size: 12px; }
.qba-btn-primary { background: var(--qba-primary); border-color: var(--qba-primary); color: var(--qba-on-primary); }
.qba-btn-primary:hover:not(:disabled) { filter: brightness(0.92); background: var(--qba-primary); border-color: var(--qba-primary); }

.qba-tabs-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.qba-segmented { display: inline-flex; background: var(--qba-seg-bg); padding: 3px; border-radius: 10px; gap: 2px; border: 1px solid var(--qba-border); }
.qba-seg-btn {
  border: 0; background: transparent; color: var(--qba-ink-2); font: inherit; font-size: 13px; font-weight: 500;
  padding: 6px 15px; border-radius: 7px; cursor: pointer; transition: 0.15s;
}
.qba-seg-btn.active { background: var(--qba-surface); color: var(--qba-ink); font-weight: 600; box-shadow: var(--qba-shadow); }
.qba-safety-pill {
  font-size: 12px; color: var(--qba-success); background: var(--qba-success-soft);
  border: 1px solid var(--qba-success); padding: 4px 12px; border-radius: 999px; font-weight: 500;
}

.qba-panel { display: flex; flex-direction: column; gap: 12px; }
.qba-kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.qba-kpi {
  background: var(--qba-surface); border: 1px solid var(--qba-border);
  border-radius: 11px; padding: 11px 14px; box-shadow: var(--qba-shadow);
}
.qba-kpi-label { font-size: 12px; color: var(--qba-ink-3); font-weight: 500; }
.qba-kpi-val { font-size: 21px; font-weight: 700; margin-top: 2px; font-variant-numeric: tabular-nums; line-height: 1.25; }
.qba-kpi-val.is-warn { color: var(--qba-warn); }
.qba-kpi-val.is-ok { color: var(--qba-success); }
.qba-kpi-sub { font-size: 11.5px; color: var(--qba-ink-3); margin-top: 3px; }

.qba-card {
  background: var(--qba-surface); border: 1px solid var(--qba-border);
  border-radius: 11px; box-shadow: var(--qba-shadow); overflow: hidden;
}
.qba-card-head {
  padding: 12px 16px; border-bottom: 1px solid var(--qba-border);
  display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
}
.qba-card-title { font-size: 13.5px; font-weight: 650; margin: 0; }
.qba-card-desc { font-size: 11.5px; color: var(--qba-ink-3); margin: 2px 0 0; }

.qba-filter-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.qba-pill {
  border: 1px solid var(--qba-border); background: var(--qba-surface); color: var(--qba-ink-2);
  font: inherit; font-size: 11.5px; font-weight: 500; padding: 3px 9px; border-radius: 999px; cursor: pointer;
}
.qba-pill.active {
  background: var(--qba-primary-soft); border-color: var(--qba-primary-border);
  color: var(--qba-primary); font-weight: 600;
}

.qba-table-wrap { width: 100%; overflow-x: auto; }
table { width: 100%; border-collapse: collapse; text-align: left; }
th {
  font-size: 11.5px; font-weight: 600; color: var(--qba-ink-3); background: var(--qba-surface-sub);
  padding: 8px 14px; border-bottom: 1px solid var(--qba-border); white-space: nowrap;
}
td { padding: 10px 14px; border-bottom: 1px solid var(--qba-border); font-size: 12.5px; vertical-align: middle; }
tr:last-child td { border-bottom: 0; }
tr.qba-clickable { cursor: pointer; }
tr.qba-clickable:hover { background: var(--qba-surface-sub); }
.qba-detail-row td { background: var(--qba-surface-sub); padding: 10px 16px; }
.qba-reason-box { font-size: 12.5px; color: var(--qba-ink-2); }

.qba-t-name { font-weight: 550; word-break: break-word; max-width: 360px; }
.qba-t-meta { font-size: 11.5px; color: var(--qba-ink-3); margin-top: 2px; }
.qba-strong { font-weight: 600; }
.qba-num { font-variant-numeric: tabular-nums; white-space: nowrap; }
.qba-muted { color: var(--qba-ink-3); }

.qba-prog-cell { min-width: 150px; }
.qba-prog-top { display: flex; justify-content: space-between; font-size: 11.5px; font-variant-numeric: tabular-nums; margin-bottom: 5px; }
.qba-prog-track { height: 6px; background: var(--qba-border); border-radius: 999px; overflow: hidden; }
.qba-prog-fill { height: 100%; border-radius: 999px; background: var(--qba-primary); transition: width 0.25s; }
.qba-prog-fill.is-done { background: var(--qba-success); }
.qba-prog-fill.is-warn { background: var(--qba-warn); }

.qba-badge {
  display: inline-flex; align-items: center; font-size: 11.5px; font-weight: 600;
  padding: 3px 9px; border-radius: 999px; white-space: nowrap;
}
.qba-badge-amber { background: var(--qba-warn-soft); color: var(--qba-warn); }
.qba-badge-green { background: var(--qba-success-soft); color: var(--qba-success); }
.qba-badge-red { background: var(--qba-danger-soft); color: var(--qba-danger); }
.qba-badge-blue { background: var(--qba-primary-soft); color: var(--qba-primary); }
.qba-badge-gray { background: var(--qba-surface-sub); color: var(--qba-ink-2); }

.qba-empty-box { padding: 26px 18px; text-align: center; font-size: 13px; color: var(--qba-ink-3); }

.qba-alert {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 14px; border-radius: 10px; font-size: 12.5px;
}
.qba-alert-danger { background: var(--qba-danger-soft); color: var(--qba-danger); border: 1px solid var(--qba-danger); }
.qba-alert-warn { background: var(--qba-warn-soft); color: var(--qba-warn); border: 1px solid var(--qba-warn); }
.qba-alert-close { border: 0; background: transparent; color: inherit; cursor: pointer; font-size: 15px; }

.qba-modal-mask {
  position: fixed; inset: 0; background: rgba(15, 23, 42, 0.55);
  display: flex; align-items: center; justify-content: center; padding: 18px; z-index: 1200;
}
.qba-modal {
  background: var(--qba-surface); border: 1px solid var(--qba-border); border-radius: 14px;
  width: 100%; max-width: 600px; overflow: hidden; box-shadow: 0 20px 50px rgba(0, 0, 0, 0.3);
}
.qba-modal-head {
  padding: 14px 18px; border-bottom: 1px solid var(--qba-border);
  display: flex; align-items: center; justify-content: space-between; font-size: 14.5px;
}
.qba-modal-body { padding: 16px 18px; max-height: 60vh; overflow-y: auto; }
.qba-modal-foot {
  padding: 11px 18px; border-top: 1px solid var(--qba-border); background: var(--qba-surface-sub);
  display: flex; justify-content: flex-end;
}
.qba-preview-summary { font-size: 13px; color: var(--qba-ink-2); margin-bottom: 12px; }
.qba-preview-list { display: flex; flex-direction: column; gap: 8px; }
.qba-preview-item {
  border: 1px solid var(--qba-border); border-radius: 9px; padding: 10px 12px;
  background: var(--qba-surface-sub);
}

.qba-toast {
  position: fixed; top: 20px; right: 20px; z-index: 1300;
  background: var(--qba-surface); color: var(--qba-ink);
  border: 1px solid var(--qba-primary-border);
  padding: 10px 16px; border-radius: 10px;
  font-size: 13px; font-weight: 500; box-shadow: 0 10px 26px rgba(0, 0, 0, 0.24);
  opacity: 0; transform: translateY(-8px); pointer-events: none; transition: 0.2s;
}
.qba-toast.show { opacity: 1; transform: translateY(0); }

@media (max-width: 820px) {
  .qba-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
