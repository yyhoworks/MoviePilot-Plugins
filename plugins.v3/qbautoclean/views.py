"""QB 自动清理插件配置表单与详情页构建（MoviePilot v3 声明式 UI）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "cron": "*/15 * * * *",
    "delay_minutes": 30,
    "downloaders": [],
    "mponly": False,
    "exclude_tags": "保留",
    "exclude_domains": "",
    "skip_paused": True,
    "max_delete_per_run": 50,
    "dry_run": False,
    # H&R 自动识别与到期清理配置
    "hr_enabled": True,
    "hr_auto_tag": True,
    "hr_tags": "H&R,HR",
    "hr_default_seed_hours": 168,
    "hr_buffer_hours": 6,
    "hr_default_ratio": 0,
    "hr_ratio_mode": "or",
    "hr_unknown_site_policy": "default_rule",
    "hr_site_rules": "",
    # 轻量站点标签与空标签回收（替代重型分类标签插件）
    "site_tag_enabled": False,
    "site_tag_prefix": "",
    "clean_unused_tags": False,
    # 单种详情页 H&R 精准核验与满期前站方 H&R 状态核验（复用 MP3 站点 Cookie）
    "hr_detail_verify_enabled": False,
    "hr_detail_verify_domains": "",
    "hr_site_verify_before_clean": False,
}


def build_form(
    downloader_options: List[Dict[str, str]],
    warnings: Optional[List[str]] = None,
) -> Tuple[List[dict], Dict[str, Any]]:
    """构建插件配置页面与默认配置。"""
    rows: List[dict] = [
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'enabled', 'label': '启用插件'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'hr_enabled', 'label': '启用 H&R 满期清理'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'hr_auto_tag', 'label': 'H&R 自动打标签'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'dry_run', 'label': '演练模式'}
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'mponly', 'label': '仅处理 MoviePilot 任务'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'skip_paused', 'label': '跳过暂停/停止任务'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'site_tag_enabled', 'label': '自动打站点标签'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'clean_unused_tags', 'label': '清理孤儿空标签'}
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'hr_detail_verify_enabled', 'label': '下载时核验详情页 H&R'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 3},
                    'content': [
                        {
                            'component': 'VSwitch',
                            'props': {'model': 'hr_site_verify_before_clean', 'label': '满期前核验站方 H&R'}
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 6},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'hr_detail_verify_domains',
                                'label': '详情页 H&R 核验站点（逗号分隔，留空=全部站点）',
                                'placeholder': '留空=全部站点，或填如 tracker.example.com,tracker.example.org',
                                'hint': '仅在下载入库时查 1 次种子详情页，识别 H3/H5 与单种天数；核验失败一律保守保护',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 6},
                    'content': [
                        {
                            'component': 'VSelect',
                            'props': {
                                'model': 'downloaders',
                                'label': '下载器',
                                'items': downloader_options,
                                'multiple': True,
                                'clearable': True,
                                'hint': '留空 = 全部已启用的 qBittorrent 实例',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 6},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'site_tag_prefix',
                                'label': '站点标签前缀（可选）',
                                'placeholder': '留空直接打站点名，例如 站点:',
                                'hint': '开启「自动打站点标签」时生效，自动合并 MP3 事件与 SitesHelper 反查站名',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VCronField',
                            'props': {
                                'model': 'cron',
                                'label': '执行周期',
                                'placeholder': '*/15 * * * *'
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'delay_minutes',
                                'label': '普通任务完成后等待（分钟）',
                                'type': 'number'
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'max_delete_per_run',
                                'label': '单轮删除上限',
                                'type': 'number'
                            }
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 6},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'exclude_tags',
                                'label': '永久豁免标签（逗号分隔）',
                                'placeholder': '保留,保种',
                                'hint': '命中后永不删除；如需到期自动清理，请移至下方 H&R 标签',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 6},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'exclude_domains',
                                'label': '永久豁免 Tracker 域名（逗号分隔）',
                                'placeholder': '留空或填写永不清理的站点域名',
                                'hint': '优先级高于 H&R 规则；需满期自动清理的站点请改填下方站点 H&R 规则',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'hr_tags',
                                'label': 'H&R 识别标签（逗号分隔）',
                                'placeholder': 'H&R,HR',
                                'hint': '带这些标签的任务按 H&R 考核处理；首个标签用于自动打标',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'hr_default_seed_hours',
                                'label': '默认 H&R 做种时长（小时）',
                                'type': 'number',
                                'hint': '未命中单站规则时生效，默认 168（7天）',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'hr_buffer_hours',
                                'label': 'H&R 安全缓冲（小时）',
                                'type': 'number',
                                'hint': '叠加在考核时长之上，防 Tracker 汇报延迟（默认 6）',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VTextField',
                            'props': {
                                'model': 'hr_default_ratio',
                                'label': '默认达标分享率（0=禁用）',
                                'type': 'number',
                                'hint': '填 0 表示只看做种时长，不靠分享率提前免除',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VSelect',
                            'props': {
                                'model': 'hr_ratio_mode',
                                'label': '分享率判定模式',
                                'items': [
                                    {'title': '做种时长 或 分享率达标（OR）', 'value': 'or'},
                                    {'title': '做种时长 且 分享率达标（AND）', 'value': 'and'},
                                ],
                                'hint': '仅在规则设置了分享率 > 0 时生效',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
                {
                    'component': 'VCol',
                    'props': {'cols': 12, 'md': 4},
                    'content': [
                        {
                            'component': 'VSelect',
                            'props': {
                                'model': 'hr_unknown_site_policy',
                                'label': '未配单站规则的 H&R 站点',
                                'items': [
                                    {'title': '使用全局默认 H&R 规则到期清理', 'value': 'default_rule'},
                                    {'title': '保守保护（未配规则绝不自动清理）', 'value': 'never_delete'},
                                ],
                                'hint': '针对 MP3 识别或带 H&R 标签但未在下方列出的站点',
                                'persistent-hint': True,
                            }
                        }
                    ]
                },
            ]
        },
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12},
                    'content': [
                        {
                            'component': 'VTextarea',
                            'props': {
                                'model': 'hr_site_rules',
                                'label': '站点 H&R 考核规则（每行一条，优先于默认规则）',
                                'rows': 4,
                                'auto-grow': True,
                                'placeholder': (
                                    'tracker.example.com | 72\n'
                                    'tracker.example.org | 120 | 2.0\n'
                                    'tracker.example.net | 7d | 1.5 | and'
                                ),
                                'hint': (
                                    '格式：域名或站名 | 最少做种时长(支持 72 / 72h / 7d) '
                                    '[| 达标分享率 [| or/and/time]]；# 开头为注释。规则行有误时保守拦截。'
                                ),
                                'persistent-hint': True,
                            }
                        }
                    ]
                }
            ]
        },
    ]

    if warnings:
        rows.append(
            {
                'component': 'VRow',
                'content': [
                    {
                        'component': 'VCol',
                        'props': {'cols': 12},
                        'content': [
                            {
                                'component': 'VAlert',
                                'props': {
                                    'type': 'warning',
                                    'variant': 'tonal',
                                    'text': '配置提示：' + '；'.join(warnings) + '。'
                                }
                            }
                        ]
                    }
                ]
            }
        )

    rows.append(
        {
            'component': 'VRow',
            'content': [
                {
                    'component': 'VCol',
                    'props': {'cols': 12},
                    'content': [
                        {
                            'component': 'VAlert',
                            'props': {
                                'type': 'info',
                                'variant': 'tonal',
                                'text': (
                                    '删除仅移除任务本身、保留全部数据文件（媒体库硬链接不受影响）。'
                                    'H&R 识别与保护始终开启；关闭「启用 H&R 满期清理」时已识别的 H&R 任务会保持保护而不自动删除。'
                                    '开启「下载时核验详情页 H&R」可在入库时复用 MP3 站点 Cookie 精确识别 H3/H5 与单种天数（失败一律保守保护）；'
                                    '开启「满期前核验站方 H&R」会在本地做种满期后、删除前再查站方 myhr.php/hnr.php 确认过关再清理。'
                                    '开启「自动打站点标签」与「清理孤儿空标签」可替代下载任务分类与标签插件。本插件静默运行。'
                                )
                            }
                        }
                    ]
                }
            ]
        }
    )

    return [{'component': 'VForm', 'content': rows}], dict(DEFAULT_CONFIG)


def build_page(
    last_run: Dict[str, Any],
    hr_watchlist: Any,
    warnings: Optional[List[str]] = None,
) -> List[dict]:
    """构建插件详情页面：最近运行摘要 + 告警提示 + H&R 做种保护监控表。"""
    components: List[dict] = []

    deleted = last_run.get("deleted") or []
    run_mode = "（演练）" if last_run.get("dry_run") else ""
    text = f"最近运行{run_mode}：{last_run.get('time') or '暂无'}"
    text += f"；结果：{last_run.get('summary') or '暂无'}"
    if isinstance(deleted, list) and deleted:
        text += "；最近删除：" + "、".join(str(name) for name in deleted[:10])
    components.append(
        {
            'component': 'VAlert',
            'props': {
                'type': 'info',
                'variant': 'tonal',
                'class': 'mb-3',
                'text': text,
            }
        }
    )

    if warnings:
        components.append(
            {
                'component': 'VAlert',
                'props': {
                    'type': 'warning',
                    'variant': 'tonal',
                    'class': 'mb-3',
                    'text': '配置提醒：' + '；'.join(warnings) + '。',
                }
            }
        )

    if isinstance(hr_watchlist, dict):
        items = hr_watchlist.get("items") or []
        total_count = int(hr_watchlist.get("total") or len(items))
    elif isinstance(hr_watchlist, list):
        items = hr_watchlist
        total_count = len(items)
    else:
        items = []
        total_count = 0

    if items:
        display_items = items[:50]
        body_rows: List[dict] = []
        for item in display_items:
            status_text = str(item.get("status_label") or item.get("reason") or "")
            color = str(item.get("status_color") or "warning")
            body_rows.append(
                {
                    'component': 'tr',
                    'content': [
                        {
                            'component': 'td',
                            'props': {'class': 'text-caption', 'style': 'word-break: break-all;'},
                            'text': str(item.get("name") or "")
                        },
                        {
                            'component': 'td',
                            'props': {'class': 'text-caption'},
                            'text': str(item.get("site") or "")
                        },
                        {
                            'component': 'td',
                            'props': {'class': 'text-caption'},
                            'text': str(item.get("source") or "")
                        },
                        {
                            'component': 'td',
                            'props': {'class': 'text-caption'},
                            'text': str(item.get("progress_text") or "")
                        },
                        {
                            'component': 'td',
                            'props': {'class': 'text-caption'},
                            'text': str(item.get("ratio_text") or "-")
                        },
                        {
                            'component': 'td',
                            'content': [
                                {
                                    'component': 'VChip',
                                    'props': {
                                        'color': color,
                                        'size': 'x-small',
                                        'variant': 'tonal',
                                    },
                                    'text': status_text,
                                }
                            ]
                        },
                    ]
                }
            )

        if total_count > len(display_items):
            card_title = f"H&R 保护监控（共 {total_count} 个任务，展示前 {len(display_items)} 条）"
        else:
            card_title = f"H&R 保护监控（共 {total_count} 个任务）"

        components.append(
            {
                'component': 'VCard',
                'props': {'variant': 'outlined'},
                'content': [
                    {
                        'component': 'VCardTitle',
                        'props': {'class': 'text-subtitle-2'},
                        'text': card_title,
                    },
                    {
                        'component': 'VTable',
                        'props': {'density': 'compact'},
                        'content': [
                            {
                                'component': 'thead',
                                'content': [
                                    {
                                        'component': 'tr',
                                        'content': [
                                            {'component': 'th', 'text': '任务名称'},
                                            {'component': 'th', 'text': '站点'},
                                            {'component': 'th', 'text': '识别来源'},
                                            {'component': 'th', 'text': '已做种 / 要求'},
                                            {'component': 'th', 'text': '分享率'},
                                            {'component': 'th', 'text': '状态'},
                                        ]
                                    }
                                ]
                            },
                            {
                                'component': 'tbody',
                                'content': body_rows
                            }
                        ]
                    }
                ]
            }
        )
    else:
        components.append(
            {
                'component': 'VAlert',
                'props': {
                    'type': 'success',
                    'variant': 'tonal',
                    'text': '当前无保护中的 H&R 任务。'
                }
            }
        )

    return components
