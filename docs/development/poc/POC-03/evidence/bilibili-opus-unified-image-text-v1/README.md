# POC-03 B站 Opus 统一图文证据

- 日期：2026-12-14（Asia/Shanghai）
- 决策：ADR-024
- 范围：POC 离线实现与契约测试
- 真实平台访问：无
- 指定真实复验地址：
  `https://www.bilibili.com/opus/1279068310513647637`

## 归一规则

| 平台来源 | 原分类 | Adapter 输出 | 保留元数据 |
|---|---|---|---|
| Opus 详情 `type=1` | 历史专栏形态 | `IMAGE_TEXT` | `opus_type=1`、`opus_content_form=ARTICLE_OPUS` |
| Opus 详情 `type=0` | 普通图文 | `IMAGE_TEXT` | `opus_type=0`、`opus_content_form=IMAGE_TEXT_OPUS` |
| `MAJOR_TYPE_ARTICLE` | Opus 历史来源 | `IMAGE_TEXT` | `source_major_type`、`legacy_article_id` |
| 旧 `/read/cv/*` | 兼容导入 | `IMAGE_TEXT` | `BILIBILI_LEGACY_ARTICLE_IMAGE_TEXT` |

抖音文章仍输出 `ARTICLE`，没有删除 `PublicationKind.ARTICLE`。

## 实现

- B站 Opus 列表归一为 `IMAGE_TEXT`。
- B站 Opus 详情 `type=1/0` 均归一为 `IMAGE_TEXT`。
- 平台稳定 ID 使用 `opus_id`。
- canonical URL 使用 `https://www.bilibili.com/opus/<opus_id>`。
- 旧 `cv` 号只写入 `legacy_article_id`。
- POC 的 B站内容详情不再分别生成 article/image-text 两个集合。
- 能力证据要求至少一条 `type=1` 被归一为图文。

## 测试

```text
ruff format: PASS
ruff check: PASS
mypy: PASS, 44 source files
pytest: 136 passed, 5 skipped, 15 subtests passed
```

5 个跳过项是宿主缺少 Playwright Chromium 的既有测试。

## 未完成

- 尚未在 ADR-024 代码版本上执行真实 B站请求。
- 需要在新的明确授权窗口复验指定 Opus 图文和至少一条 `type=1` 历史专栏形态。
- 正式 M2-01 Adapter、OpenAPI/生成类型和数据库实现仍待开始。
