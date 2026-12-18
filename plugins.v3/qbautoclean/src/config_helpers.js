/**
 * QB 任务管家配置模型、站点域名列表与结构化 H&R 规则的双向无损转换。
 */

export const DEFAULT_CONFIG_STATE = {
  enabled: false,
  cron: '*/15 * * * *',
  delay_minutes: 30,
  downloaders: [],
  mponly: false,
  exclude_tags: '保留',
  exclude_domains: '',
  skip_paused: true,
  max_delete_per_run: 50,
  dry_run: false,
  hr_enabled: true,
  hr_auto_tag: true,
  hr_tags: 'H&R,HR',
  hr_default_seed_hours: 168,
  hr_buffer_hours: 6,
  hr_default_ratio: 0,
  hr_ratio_mode: 'or',
  hr_unknown_site_policy: 'default_rule',
  hr_site_rules: '',
  site_tag_enabled: false,
  site_tag_prefix: '',
  clean_unused_tags: false,
  hr_detail_verify_enabled: false,
  hr_detail_verify_domains: '',
  hr_site_verify_before_clean: false,
}

export function normalizeBool(value, fallback = false) {
  if (value === undefined || value === null) return fallback
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  const s = String(value).trim().toLowerCase()
  if (['true', '1', 'yes', 'on'].includes(s)) return true
  if (['false', '0', 'no', 'off', ''].includes(s)) return false
  return fallback
}

export function normalizeNonNegInt(value, fallback) {
  if (value === undefined || value === null || value === '') return fallback
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return fallback
  return Math.floor(n)
}

export function normalizeNonNegFloat(value, fallback) {
  if (value === undefined || value === null || value === '') return fallback
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return fallback
  return n
}

export function parseCsvTokens(raw) {
  if (!raw) return []
  const list = Array.isArray(raw) ? raw : String(raw).split(/[,，\n]+/)
  const out = []
  const seen = new Set()
  for (const item of list) {
    const token = String(item || '').trim()
    if (!token) continue
    const key = token.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    out.push(token)
  }
  return out
}

export function serializeCsvTokens(tokens) {
  return parseCsvTokens(tokens).join(',')
}

let _ruleSeq = 0

function makeRuleId() {
  _ruleSeq += 1
  return `hr_rule_${_ruleSeq}`
}

/**
 * 解析 hr_site_rules 文本为可视化规则行 + 保留的注释/原始行（防无损丢失）。
 * 支持格式：pattern | duration(72/72h/7d/90m) [| ratio [| or/and/time]]
 */
export function parseHrRulesText(rawText) {
  const rows = []
  const comments = []
  const rawExtras = []

  const lines = String(rawText || '').split(/\r?\n/)
  for (const rawLine of lines) {
    const line = rawLine.trim()
    if (!line) continue
    if (line.startsWith('#')) {
      comments.push(line)
      continue
    }
    const parts = line.split('|').map(p => p.trim())
    if (parts.length < 2 || parts.length > 4 || !parts[0]) {
      rawExtras.push(line)
      continue
    }
    const pattern = parts[0]
    const durMatch = /^(\d+(?:\.\d+)?)\s*(d|h|m)?$/i.exec(parts[1])
    if (!durMatch) {
      rawExtras.push(line)
      continue
    }
    const duration = Number(durMatch[1])
    const unit = (durMatch[2] || 'h').toLowerCase()
    let ratio = 0
    if (parts.length >= 3 && parts[2] !== '') {
      const rVal = Number(parts[2])
      if (!Number.isFinite(rVal) || rVal < 0) {
        rawExtras.push(line)
        continue
      }
      ratio = rVal
    }
    let mode = ratio > 0 ? 'or' : 'time'
    if (parts.length >= 4 && parts[3] !== '') {
      const mLow = parts[3].toLowerCase()
      if (!['or', 'and', 'time'].includes(mLow)) {
        rawExtras.push(line)
        continue
      }
      mode = mLow
    }
    rows.push({
      _id: makeRuleId(),
      pattern,
      duration,
      unit,
      ratio,
      mode,
    })
  }
  return { rows, comments, rawExtras }
}

/**
 * 将可视化规则行序列化回 hr_rules.py 规范文本。
 */
export function serializeHrRules(rows, comments = [], rawExtras = []) {
  const out = []
  for (const c of comments || []) {
    const t = String(c || '').trim()
    if (t) out.push(t)
  }
  for (const row of rows || []) {
    const pattern = String(row.pattern || '').trim()
    if (!pattern) continue
    const duration = normalizeNonNegFloat(row.duration, 0)
    const unit = ['h', 'd', 'm'].includes(String(row.unit || 'h').toLowerCase())
      ? String(row.unit).toLowerCase()
      : 'h'
    const durText = unit === 'h' ? `${duration}` : `${duration}${unit}`
    const ratio = normalizeNonNegFloat(row.ratio, 0)
    const mode = ['or', 'and', 'time'].includes(String(row.mode || 'time').toLowerCase())
      ? String(row.mode).toLowerCase()
      : 'time'
    if (ratio > 0) {
      out.push(`${pattern} | ${durText} | ${ratio} | ${mode}`)
    } else if (mode === 'time') {
      out.push(`${pattern} | ${durText}`)
    } else {
      out.push(`${pattern} | ${durText} | 0 | ${mode}`)
    }
  }
  for (const extra of rawExtras || []) {
    const t = String(extra || '').trim()
    if (t) out.push(t)
  }
  return out.join('\n')
}

export function hydrateFormState(source = {}) {
  const src = source || {}
  const parsedRules = parseHrRulesText(src.hr_site_rules ?? DEFAULT_CONFIG_STATE.hr_site_rules)
  return {
    enabled: normalizeBool(src.enabled, DEFAULT_CONFIG_STATE.enabled),
    cron: String(src.cron || DEFAULT_CONFIG_STATE.cron).trim() || DEFAULT_CONFIG_STATE.cron,
    delay_minutes: normalizeNonNegInt(src.delay_minutes, DEFAULT_CONFIG_STATE.delay_minutes),
    downloaders: Array.isArray(src.downloaders) ? src.downloaders.map(String).filter(Boolean) : [],
    mponly: normalizeBool(src.mponly, DEFAULT_CONFIG_STATE.mponly),
    exclude_tags: src.exclude_tags !== undefined ? String(src.exclude_tags ?? '') : DEFAULT_CONFIG_STATE.exclude_tags,
    exclude_domains: src.exclude_domains !== undefined ? String(src.exclude_domains ?? '') : '',
    skip_paused: normalizeBool(src.skip_paused, DEFAULT_CONFIG_STATE.skip_paused),
    max_delete_per_run: Math.max(1, normalizeNonNegInt(src.max_delete_per_run, DEFAULT_CONFIG_STATE.max_delete_per_run)),
    dry_run: normalizeBool(src.dry_run, DEFAULT_CONFIG_STATE.dry_run),
    hr_enabled: normalizeBool(src.hr_enabled, DEFAULT_CONFIG_STATE.hr_enabled),
    hr_auto_tag: normalizeBool(src.hr_auto_tag, DEFAULT_CONFIG_STATE.hr_auto_tag),
    hr_tags: src.hr_tags !== undefined ? String(src.hr_tags ?? '') : DEFAULT_CONFIG_STATE.hr_tags,
    hr_default_seed_hours: normalizeNonNegFloat(src.hr_default_seed_hours, DEFAULT_CONFIG_STATE.hr_default_seed_hours),
    hr_buffer_hours: normalizeNonNegFloat(src.hr_buffer_hours, DEFAULT_CONFIG_STATE.hr_buffer_hours),
    hr_default_ratio: normalizeNonNegFloat(src.hr_default_ratio, DEFAULT_CONFIG_STATE.hr_default_ratio),
    hr_ratio_mode: String(src.hr_ratio_mode || 'or').toLowerCase() === 'and' ? 'and' : 'or',
    hr_unknown_site_policy:
      String(src.hr_unknown_site_policy || 'default_rule').toLowerCase() === 'never_delete'
        ? 'never_delete'
        : 'default_rule',
    site_tag_enabled: normalizeBool(src.site_tag_enabled, DEFAULT_CONFIG_STATE.site_tag_enabled),
    site_tag_prefix: String(src.site_tag_prefix ?? '').trim(),
    clean_unused_tags: normalizeBool(src.clean_unused_tags, DEFAULT_CONFIG_STATE.clean_unused_tags),
    hr_detail_verify_enabled: normalizeBool(src.hr_detail_verify_enabled, DEFAULT_CONFIG_STATE.hr_detail_verify_enabled),
    hr_detail_verify_domains_list: parseCsvTokens(src.hr_detail_verify_domains ?? ''),
    hr_site_verify_before_clean: normalizeBool(
      src.hr_site_verify_before_clean,
      DEFAULT_CONFIG_STATE.hr_site_verify_before_clean
    ),
    hr_rule_rows: parsedRules.rows,
    hr_rule_comments: parsedRules.comments,
    hr_rule_raw_extras: parsedRules.rawExtras,
  }
}

export function buildConfigPayload(state) {
  return {
    enabled: Boolean(state.enabled),
    cron: String(state.cron || DEFAULT_CONFIG_STATE.cron).trim() || DEFAULT_CONFIG_STATE.cron,
    delay_minutes: normalizeNonNegInt(state.delay_minutes, DEFAULT_CONFIG_STATE.delay_minutes),
    downloaders: Array.isArray(state.downloaders) ? state.downloaders.map(String).filter(Boolean) : [],
    mponly: Boolean(state.mponly),
    exclude_tags: String(state.exclude_tags ?? '').trim(),
    exclude_domains: String(state.exclude_domains ?? '').trim(),
    skip_paused: Boolean(state.skip_paused),
    max_delete_per_run: Math.max(1, normalizeNonNegInt(state.max_delete_per_run, 50)),
    dry_run: Boolean(state.dry_run),
    hr_enabled: Boolean(state.hr_enabled),
    hr_auto_tag: Boolean(state.hr_auto_tag),
    hr_tags: String(state.hr_tags ?? '').trim(),
    hr_default_seed_hours: normalizeNonNegFloat(state.hr_default_seed_hours, 168),
    hr_buffer_hours: normalizeNonNegFloat(state.hr_buffer_hours, 6),
    hr_default_ratio: normalizeNonNegFloat(state.hr_default_ratio, 0),
    hr_ratio_mode: state.hr_ratio_mode === 'and' ? 'and' : 'or',
    hr_unknown_site_policy: state.hr_unknown_site_policy === 'never_delete' ? 'never_delete' : 'default_rule',
    hr_site_rules: serializeHrRules(state.hr_rule_rows, state.hr_rule_comments, state.hr_rule_raw_extras),
    site_tag_enabled: Boolean(state.site_tag_enabled),
    site_tag_prefix: String(state.site_tag_prefix ?? '').trim(),
    clean_unused_tags: Boolean(state.clean_unused_tags),
    hr_detail_verify_enabled: Boolean(state.hr_detail_verify_enabled),
    hr_detail_verify_domains: serializeCsvTokens(state.hr_detail_verify_domains_list),
    hr_site_verify_before_clean: Boolean(state.hr_site_verify_before_clean),
  }
}

export function serializeSnapshot(state) {
  return JSON.stringify(buildConfigPayload(state))
}
