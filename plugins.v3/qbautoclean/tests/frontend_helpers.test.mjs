import assert from 'node:assert/strict'
import test from 'node:test'

import {
  buildConfigPayload,
  hydrateFormState,
  parseCsvTokens,
  parseHrRulesText,
  serializeHrRules,
  serializeSnapshot,
} from '../src/config_helpers.js'
import { extractConfigData, savePluginConfig, unwrapApiResponse } from '../src/api_helpers.js'

test('parseHrRulesText and serializeHrRules preserve comments, units, ratios, and malformed fallback lines', () => {
  const raw = [
    '# 兜底站点规则',
    'tracker.example.com | 168',
    'tracker.example.org | 7d | 2.5 | and',
    'tracker.example.net | 90m',
    'broken_rule_line',
  ].join('\n')

  const parsed = parseHrRulesText(raw)
  assert.equal(parsed.comments.length, 1)
  assert.equal(parsed.rows.length, 3)
  assert.deepEqual(
    parsed.rows.map(({ pattern, duration, unit, ratio, mode }) => ({ pattern, duration, unit, ratio, mode })),
    [
      { pattern: 'tracker.example.com', duration: 168, unit: 'h', ratio: 0, mode: 'time' },
      { pattern: 'tracker.example.org', duration: 7, unit: 'd', ratio: 2.5, mode: 'and' },
      { pattern: 'tracker.example.net', duration: 90, unit: 'm', ratio: 0, mode: 'time' },
    ]
  )
  assert.deepEqual(parsed.rawExtras, ['broken_rule_line'])

  const rebuilt = serializeHrRules(parsed.rows, parsed.comments, parsed.rawExtras)
  assert.equal(rebuilt, raw)
})

test('hydrateFormState and buildConfigPayload round-trip all 25 config fields cleanly', () => {
  const initial = {
    enabled: true,
    cron: '*/15 * * * *',
    delay_minutes: 30,
    downloaders: ['QB'],
    mponly: false,
    exclude_tags: '保留',
    exclude_domains: 'keep.example.com',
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
    hr_site_rules: 'tracker.example.com | 168',
    site_tag_enabled: true,
    site_tag_prefix: '',
    clean_unused_tags: true,
    hr_detail_verify_enabled: true,
    hr_detail_verify_domains: 'a.example.com,b.example.org',
    hr_site_verify_before_clean: true,
  }

  const form = hydrateFormState(initial)
  const payload = buildConfigPayload(form)
  assert.deepEqual(payload, initial)
  assert.equal(serializeSnapshot(form), JSON.stringify(initial))
})

test('parseCsvTokens deduplicates case-insensitively and handles Chinese commas', () => {
  assert.deepEqual(
    parseCsvTokens('a.example.com，b.example.org, A.EXAMPLE.COM, '),
    ['a.example.com', 'b.example.org']
  )
})

test('api_helpers unwrap and persist config via MoviePilot endpoints', async () => {
  const unwrapped = unwrapApiResponse({ success: true, data: { code: 0, data: { enabled: true } } })
  assert.equal(unwrapped.code, 0)
  assert.deepEqual(extractConfigData({ success: true, data: { enabled: true } }), { enabled: true })

  let stored = null
  const fakeApi = {
    async put(url, payload) {
      assert.equal(url, 'plugin/QBAutoClean')
      stored = payload
      return { success: true, message: '' }
    },
    async get(url) {
      assert.equal(url, 'plugin/QBAutoClean')
      return { success: true, data: stored }
    },
  }

  const persisted = await savePluginConfig(fakeApi, { enabled: true, delay_minutes: 30 })
  assert.deepEqual(persisted, { enabled: true, delay_minutes: 30 })
})
