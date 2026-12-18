<template>
  <div class="qba-root" :class="{ 'qba-root--embedded': embedded }">
    <!-- Standalone Modal Header (only shown in MP3 plugin settings dialog) -->
    <header v-if="!embedded" class="qba-standalone-head">
      <div class="qba-standalone-title">
        <div class="qba-mark">QB</div>
        <div>
          <div class="qba-head-row">
            <strong>QB 任务管家</strong>
            <span class="qba-pill-muted">插件配置</span>
          </div>
          <div class="qba-head-sub">仅删 qB 任务、绝不删本地源文件 · 支持单种详情页与站方 H&amp;R 双重核验</div>
        </div>
      </div>
      <div class="qba-head-actions">
        <span class="qba-state-pill" :class="{ 'is-on': form.enabled }">
          <span class="qba-dot"></span>
          {{ form.enabled ? '已启用' : '未启用' }}
        </span>
        <button type="button" class="qba-btn qba-btn-ghost qba-btn-sm" @click="emit('switch')">监控页</button>
        <button type="button" class="qba-icon-close" title="关闭" aria-label="关闭" @click="emit('close')">✕</button>
      </div>
    </header>

    <!-- Scrollable content wrapper when standalone -->
    <div :class="embedded ? 'qba-embedded-body' : 'qba-standalone-body'">
      <!-- Standalone Sub-tabs -->
      <div v-if="!embedded" class="qba-subtabs-bar">
        <div class="qba-segmented" role="tablist">
          <button
            type="button"
            class="qba-seg-btn"
            :class="{ active: localTab === 'hr' }"
            @click="localTab = 'hr'"
          >
            H&amp;R 与站点规则
          </button>
          <button
            type="button"
            class="qba-seg-btn"
            :class="{ active: localTab === 'cleanup' }"
            @click="localTab = 'cleanup'"
          >
            基础清理与标签
          </button>
        </div>
        <label class="qba-inline-master">
          <span>启用插件</span>
          <button
            type="button"
            class="qba-toggle"
            role="switch"
            :aria-checked="String(form.enabled)"
            @click="form.enabled = !form.enabled"
          ></button>
        </label>
      </div>

    <!-- Feedback Banners -->
    <div v-if="errorMsg" class="qba-alert qba-alert-danger">
      <span>{{ errorMsg }}</span>
      <button type="button" class="qba-alert-close" @click="errorMsg = ''">✕</button>
    </div>
    <div v-if="savedMsg" class="qba-alert qba-alert-success">
      <span>{{ savedMsg }}</span>
      <button type="button" class="qba-alert-close" @click="savedMsg = ''">✕</button>
    </div>

    <!-- SECTION: H&R & Site Rules -->
    <div v-show="activeSection === 'hr'" class="qba-stack">
      <section class="qba-card">
        <div class="qba-card-head">
          <div>
            <h2 class="qba-card-title">H&amp;R 识别与双重核验策略</h2>
            <p class="qba-card-desc">下载入库时精准辨别真/假 H&amp;R，满期删除前再次核对站方页面（任一环节异常一律保守保护）</p>
          </div>
        </div>
        <div class="qba-card-body">
          <div class="qba-switch-list">
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">下载时核验详情页 H&amp;R</div>
                <div class="qba-switch-desc">入库仅请求 1 次种子详情页，精准识别同站真 H&amp;R（如 H3/H5）与非 H&amp;R 种子，并提取单种考核天数</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.hr_detail_verify_enabled)"
                @click="form.hr_detail_verify_enabled = !form.hr_detail_verify_enabled"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">启用 H&amp;R 满期自动清理</div>
                <div class="qba-switch-desc">关闭时所有已识别的 H&amp;R 任务永久保留等待手动删除；开启后按真实做种时长 + 缓冲自动清理</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.hr_enabled)"
                @click="form.hr_enabled = !form.hr_enabled"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">满期清理前核验站方 H&amp;R 状态页</div>
                <div class="qba-switch-desc">本地做种达标后，删前查询站方 myhr.php / hnr.php（30 分钟缓存）；未达标、超时或非 NexusPHP 站一律拦截</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.hr_site_verify_before_clean)"
                @click="form.hr_site_verify_before_clean = !form.hr_site_verify_before_clean"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">自动为 H&amp;R 种子补打 qB 标签</div>
                <div class="qba-switch-desc">捕获 H&amp;R 时自动写入首个 H&amp;R 标签（当前为 <code>{{ primaryHrTag }}</code>），便于在 qB 中一眼识别</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.hr_auto_tag)"
                @click="form.hr_auto_tag = !form.hr_auto_tag"
              ></button>
            </div>
          </div>
        </div>
      </section>

      <!-- Visual Site Picker (Selected-only removable chips + on-demand picker) -->
      <section class="qba-card">
        <div class="qba-card-head">
          <div>
            <h2 class="qba-card-title">详情页 H&amp;R 核验站点</h2>
            <p class="qba-card-desc">
              仅展示已启用的核验站点，点标签上的 <code>×</code> 可直接删除；需要新增时点下方按钮从 MP 站点挑选或手动添加。
            </p>
          </div>
          <div class="qba-btn-group">
            <button type="button" class="qba-btn qba-btn-sm" @click="selectAllNexusSites">一键填入 NexusPHP 站</button>
            <button
              v-if="selectedDisplaySites.length || isWildcardSelected"
              type="button"
              class="qba-btn qba-btn-ghost qba-btn-sm"
              @click="clearDetailDomains"
            >
              清空
            </button>
          </div>
        </div>
        <div class="qba-card-body">
          <div v-if="isAllSitesMode" class="qba-alert qba-alert-info" style="margin-bottom: 12px;">
            <span>
              当前未限定具体站点（{{ isWildcardSelected ? '通配符 *' : '列表为空' }}），默认核验<strong>全部</strong>带详情页链接的站点。若只想核验指定站点，请从下方添加或点右上角「一键填入 NexusPHP 站」。
            </span>
          </div>

          <!-- Selected removable chips ONLY -->
          <div v-if="selectedDisplaySites.length" class="qba-selected-block">
            <div class="qba-site-group-head">
              <span>已启用详情页核验（点 × 直接移除）</span>
              <span class="qba-count-accent">共 {{ selectedDisplaySites.length }} 个</span>
            </div>
            <div class="qba-chip-grid">
              <span
                v-for="item in selectedDisplaySites"
                :key="item.domain"
                class="qba-selected-chip"
                :title="item.domain"
              >
                <span>{{ item.name }}</span>
                <span v-if="item.arch && item.arch !== 'NexusPHP'" class="qba-chip-arch">{{ item.arch }}</span>
                <button
                  type="button"
                  class="qba-chip-del-btn"
                  :title="`移除 ${item.name} (${item.domain})`"
                  :aria-label="`移除 ${item.name}`"
                  @click="removeDomain(item.domain)"
                >
                  ×
                </button>
              </span>
            </div>
          </div>

          <!-- Add Toolbar -->
          <div class="qba-site-toolbar" :style="selectedDisplaySites.length ? 'margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--qba-border);' : ''">
            <button
              type="button"
              class="qba-btn qba-btn-sm"
              @click="pickerOpen = !pickerOpen"
            >
              {{ pickerOpen ? '收起 MP 站点候选 ▴' : `+ 从 MP 站点添加（剩余 ${unselectedSites.length} 站）▾` }}
            </button>
            <div class="qba-custom-add">
              <input
                v-model="customDomainInput"
                type="text"
                class="qba-input qba-input-sm"
                placeholder="手动输入域名添加..."
                @keydown.enter.prevent="addCustomDomain"
              />
              <button type="button" class="qba-btn qba-btn-sm" @click="addCustomDomain">添加</button>
            </div>
          </div>

          <!-- On-demand Candidate Picker (only unselected sites) -->
          <div v-if="pickerOpen" class="qba-picker-drawer">
            <div class="qba-picker-search-row">
              <input
                v-model="siteKeyword"
                type="text"
                class="qba-input qba-input-sm"
                placeholder="搜索未添加的站名或域名..."
              />
            </div>

            <div v-if="filteredUnselectedNexus.length" class="qba-site-group">
              <div class="qba-site-group-head">
                <span>未添加的 NexusPHP 站点（点击加入）</span>
              </div>
              <div class="qba-chip-grid">
                <button
                  v-for="site in filteredUnselectedNexus"
                  :key="site.domain"
                  type="button"
                  class="qba-site-chip"
                  :title="`点击加入：${site.domain}`"
                  @click="addDomain(site.domain)"
                >
                  <span>+ {{ site.name }}</span>
                </button>
              </div>
            </div>

            <div v-if="filteredUnselectedOther.length" class="qba-site-group">
              <div class="qba-site-group-head">
                <span>未添加的非 NexusPHP / 公开站（一般无需加入）</span>
              </div>
              <div class="qba-chip-grid">
                <button
                  v-for="site in filteredUnselectedOther"
                  :key="site.domain"
                  type="button"
                  class="qba-site-chip"
                  :title="`点击加入：${site.domain}`"
                  @click="addDomain(site.domain)"
                >
                  <span>+ {{ site.name }}</span>
                  <span class="qba-chip-arch">{{ site.arch }}</span>
                </button>
              </div>
            </div>

            <div v-if="!filteredUnselectedNexus.length && !filteredUnselectedOther.length" class="qba-empty-inline">
              {{ unselectedSites.length ? '没有匹配的未添加站点。' : 'MoviePilot 中全部启用站点均已添加。' }}
            </div>
          </div>
        </div>
      </section>

      <!-- Structured Site H&R Rules Editor -->
      <section class="qba-card">
        <div class="qba-card-head">
          <div>
            <h2 class="qba-card-title">兜底站点 H&amp;R 考核规则（结构化编辑）</h2>
            <p class="qba-card-desc">用于非 NexusPHP 的有 H&amp;R 站点或需要整站覆盖最短做种时长的站点；保存后自动生成标准规则文本</p>
          </div>
          <button type="button" class="qba-btn qba-btn-sm" @click="addHrRule">+ 添加站点规则</button>
        </div>
        <div class="qba-card-body">
          <div v-if="form.hr_rule_rows.length" class="qba-rule-table">
            <div class="qba-rule-row qba-rule-head">
              <div>站点域名或中文站名</div>
              <div>最短做种</div>
              <div>单位</div>
              <div>达标分享率</div>
              <div>判定模式</div>
              <div></div>
            </div>
            <div v-for="(row, idx) in form.hr_rule_rows" :key="row._id" class="qba-rule-row">
              <input
                v-model="row.pattern"
                type="text"
                class="qba-input qba-input-sm"
                placeholder="如 tracker.example.com 或 站名"
              />
              <input
                v-model.number="row.duration"
                type="number"
                min="0"
                step="1"
                class="qba-input qba-input-sm"
              />
              <select v-model="row.unit" class="qba-select qba-input-sm">
                <option value="h">小时</option>
                <option value="d">天</option>
                <option value="m">分钟</option>
              </select>
              <input
                v-model.number="row.ratio"
                type="number"
                min="0"
                step="0.1"
                class="qba-input qba-input-sm"
                placeholder="0=禁用"
              />
              <select v-model="row.mode" class="qba-select qba-input-sm">
                <option value="time">仅时长</option>
                <option value="or">或分享率</option>
                <option value="and">且分享率</option>
              </select>
              <button
                type="button"
                class="qba-btn qba-btn-danger-text qba-btn-sm"
                title="删除此规则"
                @click="removeHrRule(idx)"
              >
                ✕
              </button>
            </div>
          </div>
          <div v-else class="qba-empty-inline">
            当前没有整站兜底规则。NexusPHP 站点可通过上方「详情页核验」按单种精准识别；如有异构 H&amp;R 站点可点右上角添加。
          </div>

          <div v-if="form.hr_rule_raw_extras.length" class="qba-alert qba-alert-warn" style="margin-top: 12px;">
            <div>
              <strong>检测到 {{ form.hr_rule_raw_extras.length }} 条无法解析的旧规则行（会触发保守拦截）：</strong>
              <div class="qba-mono-sm">{{ form.hr_rule_raw_extras.join(' ; ') }}</div>
            </div>
            <button type="button" class="qba-btn qba-btn-sm" @click="form.hr_rule_raw_extras = []">清除异常行</button>
          </div>
        </div>
      </section>

      <!-- Collapsible Advanced H&R Parameters -->
      <details class="qba-advanced">
        <summary>
          <span>高级 H&amp;R 参数（全局默认时长、安全缓冲、识别标签、未知站点策略）</span>
          <span class="qba-adv-arrow">展开 / 收起</span>
        </summary>
        <div class="qba-form-grid">
          <div class="qba-field">
            <label>默认 H&amp;R 做种时长（小时）</label>
            <input v-model.number="form.hr_default_seed_hours" type="number" min="0" class="qba-input" />
            <span class="qba-hint">未提取到单种天数且未命中站点规则时生效，默认 168（7 天）</span>
          </div>
          <div class="qba-field">
            <label>安全缓冲时长（小时）</label>
            <input v-model.number="form.hr_buffer_hours" type="number" min="0" class="qba-input" />
            <span class="qba-hint">叠加在考核时长之上，防 Tracker 汇报延迟（默认 6）</span>
          </div>
          <div class="qba-field">
            <label>H&amp;R 识别标签（逗号分隔）</label>
            <input v-model="form.hr_tags" type="text" class="qba-input" placeholder="H&R,HR" />
            <span class="qba-hint">首个标签用于自动补标</span>
          </div>
          <div class="qba-field">
            <label>默认达标分享率（0 = 禁用）</label>
            <input v-model.number="form.hr_default_ratio" type="number" min="0" step="0.1" class="qba-input" />
            <span class="qba-hint">填 0 表示严格只按做种时长考核</span>
          </div>
          <div class="qba-field">
            <label>分享率判定模式</label>
            <select v-model="form.hr_ratio_mode" class="qba-select">
              <option value="or">做种时长 或 分享率达标（OR）</option>
              <option value="and">做种时长 且 分享率达标（AND）</option>
            </select>
          </div>
          <div class="qba-field">
            <label>未配单站规则的 H&amp;R 站点</label>
            <select v-model="form.hr_unknown_site_policy" class="qba-select">
              <option value="default_rule">使用全局默认 H&amp;R 规则到期清理</option>
              <option value="never_delete">保守保护（未配规则绝不自动清理）</option>
            </select>
          </div>
        </div>
      </details>
    </div>

    <!-- SECTION: Basic Cleanup & Tags -->
    <div v-show="activeSection === 'cleanup'" class="qba-stack">
      <section class="qba-card">
        <div class="qba-card-head">
          <div>
            <h2 class="qba-card-title">基础清理与安全边界</h2>
            <p class="qba-card-desc">控制定时巡检频率、作用范围与永久豁免条件（清理永远只删任务、不删源文件）</p>
          </div>
        </div>
        <div class="qba-card-body">
          <div class="qba-switch-list" style="margin-bottom: 18px;">
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">启用插件定时清理与事件监听</div>
                <div class="qba-switch-desc">关闭后停止定时巡检与入库 H&amp;R 监听</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.enabled)"
                @click="form.enabled = !form.enabled"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">跳过暂停 / 停止状态任务</div>
                <div class="qba-switch-desc">兼容 qB 4.x paused* 与 5.x stopped*，避免清掉手动暂停的任务</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.skip_paused)"
                @click="form.skip_paused = !form.skip_paused"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">仅处理 MoviePilot 下发的任务</div>
                <div class="qba-switch-desc">开启后忽略手动直接添加到 qB 的任务（仅处理带 MOVIEPILOT 标签的任务）</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.mponly)"
                @click="form.mponly = !form.mponly"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">演练模式（只出报告不删除）</div>
                <div class="qba-switch-desc">开启后仅统计候选与写日志，不修改 qB 标签、不删除任何任务</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.dry_run)"
                @click="form.dry_run = !form.dry_run"
              ></button>
            </div>
          </div>

          <div class="qba-form-grid">
            <div class="qba-field">
              <label>定时巡检周期（Cron）</label>
              <input v-model="form.cron" type="text" class="qba-input" placeholder="*/15 * * * *" />
              <span class="qba-hint">默认每 15 分钟静默巡检一次</span>
            </div>
            <div class="qba-field">
              <label>普通任务完成后等待（分钟）</label>
              <input v-model.number="form.delay_minutes" type="number" min="0" class="qba-input" />
              <span class="qba-hint">给媒体库整理与硬链接留出缓冲时间</span>
            </div>
            <div class="qba-field">
              <label>单轮删除上限</label>
              <input v-model.number="form.max_delete_per_run" type="number" min="1" class="qba-input" />
              <span class="qba-hint">防异常批次一次性删除过多任务</span>
            </div>
            <div class="qba-field">
              <label>作用下载器（不选 = 全部 qBittorrent）</label>
              <div class="qba-chip-grid" style="margin-top: 2px;">
                <button
                  v-for="dl in availableDownloaders"
                  :key="dl.value"
                  type="button"
                  class="qba-site-chip"
                  :class="{ selected: form.downloaders.includes(dl.value) }"
                  @click="toggleDownloader(dl.value)"
                >
                  <span>{{ form.downloaders.includes(dl.value) ? '✓' : '+' }} {{ dl.title }}</span>
                </button>
                <span v-if="!availableDownloaders.length" class="qba-hint">默认作用于全部已启用 qBittorrent 实例</span>
              </div>
            </div>
            <div class="qba-field">
              <label>永久豁免标签（逗号分隔）</label>
              <input v-model="form.exclude_tags" type="text" class="qba-input" placeholder="保留,保种" />
              <span class="qba-hint">最高优先级，命中后永不删除</span>
            </div>
            <div class="qba-field">
              <label>永久豁免 Tracker 域名（逗号分隔）</label>
              <input v-model="form.exclude_domains" type="text" class="qba-input" placeholder="留空或填永不清理的站点域名" />
              <span class="qba-hint">如需到期自动清理，请使用 H&amp;R 规则而非永久豁免</span>
            </div>
          </div>
        </div>
      </section>

      <section class="qba-card">
        <div class="qba-card-head">
          <div>
            <h2 class="qba-card-title">站点标签与孤儿空标签回收</h2>
            <p class="qba-card-desc">轻量替代重型分类标签插件，单插件闭环管理 qB 标签</p>
          </div>
        </div>
        <div class="qba-card-body">
          <div class="qba-switch-list">
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">自动打站点标签</div>
                <div class="qba-switch-desc">入库实时打标 + 巡检惰性补标，不为本轮待删任务无效写入</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.site_tag_enabled)"
                @click="form.site_tag_enabled = !form.site_tag_enabled"
              ></button>
            </div>
            <div class="qba-switch-item">
              <div>
                <div class="qba-switch-title">清理孤儿空标签</div>
                <div class="qba-switch-desc">每轮回收无任何任务使用的空标签，自动保护内置标签、豁免标签与 H&amp;R 标签</div>
              </div>
              <button
                type="button"
                class="qba-toggle"
                role="switch"
                :aria-checked="String(form.clean_unused_tags)"
                @click="form.clean_unused_tags = !form.clean_unused_tags"
              ></button>
            </div>
          </div>
          <div class="qba-field" style="margin-top: 14px; max-width: 340px;">
            <label>站点标签前缀（可选）</label>
            <input v-model="form.site_tag_prefix" type="text" class="qba-input" placeholder="留空直接打中文站名，例如：站点:" />
          </div>
        </div>
      </section>
    </div>

    </div>

    <!-- Save Bar: Sticky when embedded & dirty, fixed footer when standalone -->
    <footer v-if="!embedded" class="qba-standalone-foot">
      <button type="button" class="qba-btn qba-btn-ghost" :disabled="!isDirty || saving" @click="resetForm">放弃更改</button>
      <div class="qba-btn-group">
        <button type="button" class="qba-btn" @click="emit('close')">取消</button>
        <button type="button" class="qba-btn qba-btn-primary" :disabled="saving" @click="saveConfig">
          {{ saving ? '保存中...' : '保存配置' }}
        </button>
      </div>
    </footer>

    <div v-else class="qba-save-bar" :class="{ visible: isDirty }">
      <span>你有未保存的配置修改</span>
      <div class="qba-btn-group">
        <button type="button" class="qba-btn qba-btn-sm qba-btn-dark-ghost" :disabled="saving" @click="resetForm">
          放弃更改
        </button>
        <button type="button" class="qba-btn qba-btn-sm qba-btn-primary" :disabled="saving" @click="saveConfig">
          {{ saving ? '保存中...' : '保存并热重载' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { fetchPluginStatus, savePluginConfig } from './api_helpers.js'
import {
  buildConfigPayload,
  hydrateFormState,
  parseCsvTokens,
  serializeSnapshot,
} from './config_helpers.js'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  initialConfig: { type: Object, default: () => ({}) },
  embedded: { type: Boolean, default: false },
  section: { type: String, default: 'all' },
  sites: { type: Array, default: () => [] },
  downloaders: { type: Array, default: () => [] },
})

const emit = defineEmits(['save', 'close', 'switch', 'layout'])

const localTab = ref('hr')
const pickerOpen = ref(false)
const siteKeyword = ref('')
const customDomainInput = ref('')
const fetchedSites = ref([])
const fetchedDownloaders = ref([])
const ready = ref(false)
const saving = ref(false)
const errorMsg = ref('')
const savedMsg = ref('')
const savedSnapshot = ref('')
let savedRawSource = {}

const form = reactive(hydrateFormState({}))

const activeSection = computed(() => (props.section === 'all' ? localTab.value : props.section))
const availableSites = computed(() => (props.sites.length ? props.sites : fetchedSites.value))
const availableDownloaders = computed(() =>
  props.downloaders.length ? props.downloaders : fetchedDownloaders.value
)

const nexusSites = computed(() => availableSites.value.filter(s => s.is_nexusphp))
const siteByDomainMap = computed(() => {
  const m = new Map()
  for (const s of availableSites.value) {
    m.set(String(s.domain || '').toLowerCase(), s)
  }
  return m
})

function matchKeyword(site) {
  const kw = siteKeyword.value.trim().toLowerCase()
  if (!kw) return true
  return `${site.name || ''} ${site.domain || ''} ${site.arch || ''}`.toLowerCase().includes(kw)
}

const isWildcardSelected = computed(() => form.hr_detail_verify_domains_list.some(d => d.trim() === '*'))
const isAllSitesMode = computed(() => isWildcardSelected.value || form.hr_detail_verify_domains_list.length === 0)
const selectedDomainSet = computed(
  () => new Set(form.hr_detail_verify_domains_list.filter(d => d.trim() !== '*').map(d => d.toLowerCase()))
)

const selectedDisplaySites = computed(() =>
  form.hr_detail_verify_domains_list
    .filter(d => d.trim() !== '*')
    .map(dom => {
      const low = dom.toLowerCase()
      const hit = siteByDomainMap.value.get(low)
      return hit
        ? { name: hit.name, domain: hit.domain, arch: hit.arch }
        : { name: dom, domain: dom, arch: '自定义' }
    })
)

const unselectedSites = computed(() =>
  availableSites.value.filter(s => !selectedDomainSet.value.has(String(s.domain || '').toLowerCase()))
)
const filteredUnselectedNexus = computed(() =>
  unselectedSites.value.filter(s => s.is_nexusphp && matchKeyword(s))
)
const filteredUnselectedOther = computed(() =>
  unselectedSites.value.filter(s => !s.is_nexusphp && matchKeyword(s))
)

const primaryHrTag = computed(() => parseCsvTokens(form.hr_tags)[0] || 'H&R')
const isDirty = computed(() => ready.value && serializeSnapshot(form) !== savedSnapshot.value)

function applySource(source) {
  const hydrated = hydrateFormState(source || {})
  Object.assign(form, hydrated)
  savedRawSource = buildConfigPayload(form)
}

function isDomainSelected(domain) {
  return selectedDomainSet.value.has(String(domain || '').toLowerCase())
}

function stripWildcard() {
  form.hr_detail_verify_domains_list = form.hr_detail_verify_domains_list.filter(d => d.trim() !== '*')
}

function addDomain(domain) {
  const low = String(domain || '').trim().toLowerCase()
  if (!low) return
  stripWildcard()
  if (!isDomainSelected(low)) {
    form.hr_detail_verify_domains_list.push(low)
  }
}

function removeDomain(domain) {
  const low = String(domain || '').trim().toLowerCase()
  if (!low) return
  form.hr_detail_verify_domains_list = form.hr_detail_verify_domains_list.filter(
    d => d.trim().toLowerCase() !== low
  )
}

function selectAllNexusSites() {
  const target = nexusSites.value.map(s => s.domain.toLowerCase())
  if (!target.length) return
  form.hr_detail_verify_domains_list = [...target]
}

function clearDetailDomains() {
  form.hr_detail_verify_domains_list = []
}

function addCustomDomain() {
  const tokens = parseCsvTokens(customDomainInput.value)
  if (!tokens.length) return
  if (tokens.includes('*')) {
    form.hr_detail_verify_domains_list = ['*']
    customDomainInput.value = ''
    return
  }
  stripWildcard()
  for (const tok of tokens) {
    if (!isDomainSelected(tok)) {
      form.hr_detail_verify_domains_list.push(tok.toLowerCase())
    }
  }
  customDomainInput.value = ''
}

function addHrRule() {
  form.hr_rule_rows.push({
    _id: `hr_new_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
    pattern: '',
    duration: 168,
    unit: 'h',
    ratio: 0,
    mode: 'time',
  })
}

function removeHrRule(idx) {
  form.hr_rule_rows.splice(idx, 1)
}

function toggleDownloader(name) {
  const idx = form.downloaders.indexOf(name)
  if (idx >= 0) form.downloaders.splice(idx, 1)
  else form.downloaders.push(name)
}

function resetForm() {
  applySource(savedRawSource)
  savedSnapshot.value = serializeSnapshot(form)
  errorMsg.value = ''
  savedMsg.value = ''
}

async function saveConfig() {
  if (saving.value) return
  saving.value = true
  errorMsg.value = ''
  savedMsg.value = ''
  try {
    const payload = buildConfigPayload(form)
    if (props.embedded) {
      const persisted = await savePluginConfig(props.api, payload)
      applySource(persisted)
      savedSnapshot.value = serializeSnapshot(form)
      emit('save', persisted)
      savedMsg.value = '配置已保存并热重载生效'
    } else {
      emit('save', payload)
      savedRawSource = payload
      savedSnapshot.value = serializeSnapshot(form)
      savedMsg.value = '配置已提交给 MoviePilot 保存'
    }
  } catch (err) {
    errorMsg.value = err?.message || '配置保存失败'
  } finally {
    saving.value = false
  }
}

watch(isDirty, dirty => {
  if (dirty) savedMsg.value = ''
})

watch(
  () => props.initialConfig,
  val => {
    if (!ready.value || isDirty.value) return
    applySource(val)
    savedSnapshot.value = serializeSnapshot(form)
  },
  { deep: true }
)

onMounted(async () => {
  if (!props.embedded) {
    emit('layout', { maxWidth: '58rem' })
  }
  applySource(props.initialConfig)
  await nextTick()
  savedSnapshot.value = serializeSnapshot(form)
  ready.value = true

  if (!props.sites.length && props.api?.get) {
    try {
      const st = await fetchPluginStatus(props.api)
      if (Array.isArray(st?.sites)) fetchedSites.value = st.sites
      if (Array.isArray(st?.downloaders)) fetchedDownloaders.value = st.downloaders
    } catch {
      // Standalone fallback when status API is not reachable
    }
  }
})
</script>

<style scoped>
.qba-root {
  --qba-bg: transparent;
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
  --qba-shadow: 0 2px 10px rgba(0, 0, 0, 0.05);
  color: var(--qba-ink);
  font-family: inherit;
  line-height: 1.5;
}

:global(.v-theme--dark) .qba-root {
  --qba-surface-sub: rgba(var(--v-theme-on-surface, 231, 227, 252), 0.05);
  --qba-surface-hover: rgba(var(--v-theme-on-surface, 231, 227, 252), 0.09);
  --qba-shadow: 0 2px 12px rgba(0, 0, 0, 0.22);
}

.qba-root:not(.qba-root--embedded) {
  display: flex;
  flex-direction: column;
  width: 100%;
  max-height: 86vh;
  background: var(--qba-surface);
  border: 1px solid var(--qba-border);
  border-radius: 14px;
  overflow: hidden;
}

.qba-standalone-head {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 13px 18px; border-bottom: 1px solid var(--qba-border);
  background: var(--qba-surface); flex-shrink: 0;
}
.qba-standalone-body {
  flex: 1; min-height: 0; overflow-y: auto;
  padding: 14px 18px 18px;
  background: rgb(var(--v-theme-background, 244, 245, 250));
}
.qba-embedded-body { display: block; }
.qba-icon-close {
  width: 30px; height: 30px; border-radius: 8px; border: 1px solid transparent;
  background: transparent; color: var(--qba-ink-2); cursor: pointer; font-size: 14px;
  display: grid; place-items: center; transition: 0.14s;
}
.qba-icon-close:hover { background: var(--qba-surface-hover); color: var(--qba-ink); }
.qba-standalone-title { display: flex; align-items: center; gap: 10px; }
.qba-mark {
  width: 32px; height: 32px; border-radius: 8px; background: var(--qba-primary); color: var(--qba-on-primary);
  display: grid; place-items: center; font-weight: 700; font-size: 13px; flex-shrink: 0;
}
.qba-head-row { display: flex; align-items: center; gap: 8px; font-size: 15px; }
.qba-head-sub { font-size: 11.5px; color: var(--qba-ink-3); margin-top: 1px; }
.qba-head-actions { display: flex; align-items: center; gap: 8px; }
.qba-pill-muted {
  font-size: 11px; font-weight: 600; color: var(--qba-ink-2);
  background: var(--qba-surface-sub); border: 1px solid var(--qba-border);
  padding: 1px 8px; border-radius: 999px;
}
.qba-state-pill {
  display: inline-flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 600;
  color: var(--qba-ink-3); padding: 4px 10px; border-radius: 999px;
  border: 1px solid var(--qba-border); background: var(--qba-surface);
}
.qba-state-pill.is-on { color: var(--qba-success); border-color: var(--qba-success); background: var(--qba-success-soft); }
.qba-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }

.qba-subtabs-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  margin-bottom: 14px;
}
.qba-inline-master { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; }

.qba-segmented { display: inline-flex; background: var(--qba-seg-bg); padding: 3px; border-radius: 10px; gap: 2px; }
.qba-seg-btn {
  border: 0; background: transparent; color: var(--qba-ink-2); font: inherit; font-size: 13px; font-weight: 500;
  padding: 6px 14px; border-radius: 7px; cursor: pointer; transition: 0.15s;
}
.qba-seg-btn.active { background: var(--qba-surface); color: var(--qba-ink); font-weight: 600; box-shadow: var(--qba-shadow); }

.qba-stack { display: flex; flex-direction: column; gap: 12px; }

.qba-card {
  background: var(--qba-surface); border: 1px solid var(--qba-border);
  border-radius: 11px; box-shadow: var(--qba-shadow); overflow: hidden;
}
.qba-card-head {
  padding: 12px 16px; border-bottom: 1px solid var(--qba-border);
  display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
}
.qba-card-title { font-size: 13.5px; font-weight: 650; margin: 0; color: var(--qba-ink); }
.qba-card-desc { font-size: 12px; color: var(--qba-ink-3); margin: 2px 0 0; }
.qba-card-body { padding: 14px 16px; }

.qba-switch-list { display: flex; flex-direction: column; }
.qba-switch-item {
  display: flex; align-items: center; justify-content: space-between; gap: 14px;
  padding: 9px 0; border-bottom: 1px solid var(--qba-border);
}
.qba-switch-item:first-child { padding-top: 0; }
.qba-switch-item:last-child { border-bottom: 0; padding-bottom: 0; }
.qba-switch-title { font-size: 13px; font-weight: 600; }
.qba-switch-desc { font-size: 12px; color: var(--qba-ink-3); margin-top: 1px; }
.qba-switch-desc code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  background: var(--qba-surface-sub); padding: 1px 5px; border-radius: 4px; font-size: 12px;
}

.qba-toggle {
  position: relative; width: 42px; height: 24px; flex-shrink: 0;
  background: var(--qba-border-strong); border-radius: 999px; cursor: pointer;
  border: 0; transition: background 0.18s;
}
.qba-toggle::after {
  content: ""; position: absolute; top: 3px; left: 3px; width: 18px; height: 18px;
  border-radius: 50%; background: #fff; box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
  transition: transform 0.18s;
}
.qba-toggle[aria-checked="true"] { background: var(--qba-primary); }
.qba-toggle[aria-checked="true"]::after { transform: translateX(18px); }

.qba-site-toolbar {
  display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  margin-bottom: 14px;
}
.qba-site-toolbar > .qba-input { max-width: 240px; }
.qba-custom-add { display: flex; align-items: center; gap: 6px; }
.qba-custom-add .qba-input { width: 200px; }

.qba-selected-block { display: flex; flex-direction: column; gap: 6px; }
.qba-selected-chip {
  border: 1px solid var(--qba-primary-border);
  background: var(--qba-primary-soft);
  color: var(--qba-primary);
  font-size: 12.5px; font-weight: 600;
  padding: 3px 6px 3px 10px; border-radius: 8px;
  display: inline-flex; align-items: center; gap: 6px;
}
.qba-chip-del-btn {
  width: 18px; height: 18px; border-radius: 50%; border: 0;
  background: transparent; color: var(--qba-primary);
  font-size: 14px; line-height: 1; cursor: pointer;
  display: inline-grid; place-items: center; transition: 0.12s;
}
.qba-chip-del-btn:hover {
  background: var(--qba-danger-soft); color: var(--qba-danger);
}
.qba-picker-drawer {
  margin-top: 12px; padding: 12px 14px; border-radius: 10px;
  background: var(--qba-surface-sub); border: 1px solid var(--qba-border);
  display: flex; flex-direction: column; gap: 11px;
}
.qba-picker-search-row { max-width: 260px; }
.qba-site-group { margin-top: 0; }
.qba-site-group-head {
  font-size: 12px; font-weight: 600; color: var(--qba-ink-3);
  margin-bottom: 7px; display: flex; align-items: center; justify-content: space-between;
}
.qba-count-accent { color: var(--qba-primary); }

.qba-chip-grid { display: flex; flex-wrap: wrap; gap: 7px; }
.qba-site-chip {
  border: 1px solid var(--qba-border-strong); background: var(--qba-surface); color: var(--qba-ink-2);
  font: inherit; font-size: 12px; font-weight: 500;
  padding: 4px 10px; border-radius: 8px; cursor: pointer;
  display: inline-flex; align-items: center; gap: 5px; transition: 0.12s;
}
.qba-site-chip:hover { border-color: var(--qba-primary); color: var(--qba-primary); background: var(--qba-primary-soft); }
.qba-chip-arch {
  font-size: 10.5px; padding: 1px 5px; border-radius: 999px;
  background: var(--qba-surface-sub); color: var(--qba-ink-3);
}

.qba-rule-row {
  display: grid; grid-template-columns: minmax(150px, 1.8fr) 82px 76px 84px 104px 34px;
  gap: 7px; align-items: center; padding: 6px 0; border-bottom: 1px solid var(--qba-border);
}
.qba-rule-row:last-child { border-bottom: 0; }
.qba-rule-head { font-size: 11.5px; font-weight: 600; color: var(--qba-ink-3); padding-top: 0; }

.qba-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 15px 20px; }
.qba-field { display: flex; flex-direction: column; gap: 5px; }
.qba-field label { font-size: 12.5px; font-weight: 600; color: var(--qba-ink); }
.qba-hint { font-size: 11.5px; color: var(--qba-ink-3); }

.qba-input, .qba-select {
  width: 100%; border: 1px solid var(--qba-border-strong); border-radius: 8px;
  padding: 7px 10px; font: inherit; font-size: 13px; color: var(--qba-ink);
  background: var(--qba-surface);
}
.qba-select option {
  background: var(--qba-surface);
  color: var(--qba-ink);
}
.qba-input-sm { padding: 6px 9px; font-size: 12.5px; }
.qba-input:focus, .qba-select:focus {
  outline: none; border-color: var(--qba-primary);
  box-shadow: 0 0 0 3px var(--qba-primary-soft);
}

.qba-btn-group { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.qba-btn {
  border: 1px solid var(--qba-border-strong); background: var(--qba-surface); color: var(--qba-ink);
  font: inherit; font-size: 13px; font-weight: 500;
  padding: 7px 14px; border-radius: 8px; cursor: pointer;
  display: inline-flex; align-items: center; gap: 6px; transition: 0.15s;
}
.qba-btn:hover:not(:disabled) { background: var(--qba-surface-hover); }
.qba-btn:disabled { opacity: 0.55; cursor: not-allowed; }
.qba-btn-sm { padding: 5px 10px; font-size: 12px; }
.qba-btn-primary { background: var(--qba-primary); border-color: var(--qba-primary); color: var(--qba-on-primary); }
.qba-btn-primary:hover:not(:disabled) { filter: brightness(0.92); background: var(--qba-primary); border-color: var(--qba-primary); }
.qba-btn-ghost { border-color: transparent; background: transparent; color: var(--qba-ink-2); }
.qba-btn-ghost:hover:not(:disabled) { background: var(--qba-surface-hover); color: var(--qba-ink); }
.qba-btn-danger-text { border-color: transparent; background: transparent; color: var(--qba-danger); }
.qba-btn-danger-text:hover { background: var(--qba-danger-soft); }
.qba-btn-dark-ghost { background: transparent; border-color: var(--qba-border-strong); color: var(--qba-ink-2); }
.qba-btn-dark-ghost:hover:not(:disabled) { background: var(--qba-surface-hover); color: var(--qba-ink); }

.qba-advanced {
  background: var(--qba-surface); border: 1px solid var(--qba-border);
  border-radius: 12px; padding: 14px 20px;
}
.qba-advanced summary {
  cursor: pointer; font-size: 13.5px; font-weight: 600; color: var(--qba-ink-2);
  list-style: none; display: flex; align-items: center; justify-content: space-between;
}
.qba-advanced[open] summary { margin-bottom: 14px; color: var(--qba-ink); }
.qba-adv-arrow { font-size: 12px; color: var(--qba-ink-3); }

.qba-empty-inline {
  font-size: 12.5px; color: var(--qba-ink-3); padding: 12px 14px;
  border-radius: 8px; background: var(--qba-surface-sub); border: 1px dashed var(--qba-border-strong);
}

.qba-alert {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 14px; border-radius: 10px; font-size: 12.5px; margin-bottom: 14px;
}
.qba-alert-danger { background: var(--qba-danger-soft); color: var(--qba-danger); border: 1px solid var(--qba-danger); }
.qba-alert-success { background: var(--qba-success-soft); color: var(--qba-success); border: 1px solid var(--qba-success); }
.qba-alert-warn { background: var(--qba-warn-soft); color: var(--qba-warn); border: 1px solid var(--qba-warn); }
.qba-alert-info { background: var(--qba-primary-soft); color: var(--qba-primary); border: 1px solid var(--qba-primary-border); }
.qba-alert-close { border: 0; background: transparent; color: inherit; cursor: pointer; font-size: 14px; }
.qba-mono-sm { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; margin-top: 3px; }

.qba-standalone-foot {
  padding: 11px 18px; border-top: 1px solid var(--qba-border);
  background: var(--qba-surface); flex-shrink: 0;
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
}

.qba-save-bar {
  position: sticky; bottom: 14px; margin-top: 16px;
  background: var(--qba-surface); color: var(--qba-ink);
  border: 1px solid var(--qba-primary-border); border-radius: 12px;
  padding: 11px 18px; display: none; align-items: center; justify-content: space-between; gap: 12px;
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.22); z-index: 20; font-size: 13px; font-weight: 500;
}
.qba-save-bar.visible { display: flex; }

@media (max-width: 780px) {
  .qba-form-grid { grid-template-columns: 1fr; }
  .qba-rule-row { grid-template-columns: 1fr 1fr; }
  .qba-rule-head { display: none; }
}
</style>
