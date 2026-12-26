# ER 模型 V1.0
本图保留 M0-02 基线，后续结构见[数据库设计](design.md)与[迁移链](../../../backend/alembic/versions/)。箭头表示被引用表 → 引用表，具体可空性、基数及唯一键以 DDL/字典为准。为避免巨大图不可读，按领域展示；`er-full.dot` 包含所有表和跨域 FK 边（自引用见 DDL）。

M0-02 正式库包含 73 张基础表与 7 张 runtime/修复表，共 80 张；以下展示业务关系，
`procrastinate` 内部表由框架迁移单独维护。

## 采集与媒体
```mermaid
flowchart LR
  creators["creators"]
  platform_credentials["platform_credentials"]
  platform_accounts["platform_accounts"]
  auth_sessions["auth_sessions"]
  monitor_cursors["monitor_cursors"]
  contents["contents"]
  publications["publications"]
  publication_versions["publication_versions"]
  content_relations["content_relations"]
  dedup_reviews["dedup_reviews"]
  merge_operations["merge_operations"]
  live_sessions["live_sessions"]
  recording_leases["recording_leases"]
  recording_runs["recording_runs"]
  recording_gaps["recording_gaps"]
  media_blobs["media_blobs"]
  media_artifacts["media_artifacts"]
  media_segments["media_segments"]
  fingerprints["fingerprints"]
  provider_configs["provider_configs"]
  creators --> platform_accounts
  platform_credentials --> auth_sessions
  platform_accounts --> monitor_cursors
  creators --> contents
  platform_accounts --> publications
  contents --> publications
  publications --> publication_versions
  contents --> content_relations
  contents --> dedup_reviews
  dedup_reviews --> merge_operations
  contents --> merge_operations
  contents --> live_sessions
  platform_accounts --> live_sessions
  live_sessions --> recording_leases
  live_sessions --> recording_runs
  live_sessions --> recording_gaps
  contents --> media_artifacts
  publication_versions --> media_artifacts
  media_blobs --> media_artifacts
  recording_runs --> media_segments
  media_artifacts --> media_segments
  media_artifacts --> fingerprints
  publication_versions --> fingerprints
```
跨域引用：

## 提示词、任务与版本
```mermaid
flowchart LR
  prompt_templates["prompt_templates"]
  prompt_versions["prompt_versions"]
  glossary_versions["glossary_versions"]
  tasks["tasks"]
  task_attempts["task_attempts"]
  task_dependencies["task_dependencies"]
  task_dispatch_generations["task_dispatch_generations"]
  workflow_runs["workflow_runs"]
  workflow_barriers["workflow_barriers"]
  workflow_barrier_members["workflow_barrier_members"]
  runtime_slots["runtime_slots"]
  local_sessions["local_sessions"]
  login_throttle["login_throttle"]
  media_holds["media_holds"]
  agent_runs["agent_runs"]
  agent_prompt_versions["agent_prompt_versions"]
  tool_calls["tool_calls"]
  documents["documents"]
  document_versions["document_versions"]
  version_inputs["version_inputs"]
  source_anchors["source_anchors"]
  version_citations["version_citations"]
  transcript_segments["transcript_segments"]
  timeline_entries["timeline_entries"]
  prompt_templates --> prompt_versions
  tasks --> task_attempts
  tasks --> task_dependencies
  tasks --> task_dispatch_generations
  task_dispatch_generations --> task_attempts
  workflow_runs --> tasks
  workflow_runs --> workflow_barriers
  workflow_barriers --> workflow_barrier_members
  tasks --> workflow_barrier_members
  task_attempts --> runtime_slots
  local_sessions --> local_sessions
  tasks --> media_holds
  task_attempts --> agent_runs
  agent_runs --> agent_prompt_versions
  prompt_versions --> agent_prompt_versions
  agent_runs --> tool_calls
  documents --> document_versions
  agent_runs --> document_versions
  document_versions --> version_inputs
  document_versions --> source_anchors
  document_versions --> version_citations
  source_anchors --> version_citations
  documents --> transcript_segments
  document_versions --> timeline_entries
  source_anchors --> timeline_entries
  document_versions --> documents
```
跨域引用：
- `prompt_templates` → `creators`
- `glossary_versions` → `creators`
- `tasks` → `contents`
- `media_holds` → `media_artifacts`
- `agent_runs` → `provider_configs`
- `documents` → `contents`
- `source_anchors` → `publication_versions`
- `source_anchors` → `media_artifacts`
- `source_anchors` → `media_segments`
- `transcript_segments` → `contents`
- `transcript_segments` → `media_artifacts`

## 财经情报与研究
```mermaid
flowchart LR
  financial_entities["financial_entities"]
  entity_aliases["entity_aliases"]
  version_entities["version_entities"]
  financial_events["financial_events"]
  intelligence_items["intelligence_items"]
  event_members["event_members"]
  claims["claims"]
  evidence["evidence"]
  verifications["verifications"]
  verification_evidence["verification_evidence"]
  creator_views["creator_views"]
  predictions["predictions"]
  prediction_results["prediction_results"]
  prediction_evidence["prediction_evidence"]
  conversations["conversations"]
  messages["messages"]
  research_runs["research_runs"]
  financial_entities --> entity_aliases
  financial_entities --> version_entities
  financial_events --> event_members
  intelligence_items --> event_members
  intelligence_items --> claims
  claims --> verifications
  verifications --> verification_evidence
  evidence --> verification_evidence
  financial_entities --> creator_views
  creator_views --> predictions
  predictions --> prediction_results
  prediction_results --> prediction_evidence
  evidence --> prediction_evidence
  conversations --> messages
  messages --> research_runs
```
跨域引用：
- `version_entities` → `document_versions`
- `financial_events` → `document_versions`
- `intelligence_items` → `document_versions`
- `intelligence_items` → `creators`
- `claims` → `document_versions`
- `evidence` → `tool_calls`
- `verifications` → `document_versions`
- `creator_views` → `document_versions`
- `creator_views` → `creators`
- `predictions` → `document_versions`
- `prediction_results` → `document_versions`
- `messages` → `documents`
- `research_runs` → `tasks`

## 检索、预算与运维
```mermaid
flowchart LR
  reports["reports"]
  search_chunks["search_chunks"]
  embedding_models["embedding_models"]
  chunk_embeddings["chunk_embeddings"]
  budget_periods["budget_periods"]
  usage_reservations["usage_reservations"]
  usage_ledger["usage_ledger"]
  schedules["schedules"]
  schedule_occurrences["schedule_occurrences"]
  outbox["outbox"]
  event_cursor["event_cursor"]
  domain_events["domain_events"]
  notifications["notifications"]
  settings["settings"]
  audit_log["audit_log"]
  backup_runs["backup_runs"]
  version_evidence["version_evidence"]
  stage_reuse["stage_reuse"]
  export_runs["export_runs"]
  search_chunks --> chunk_embeddings
  embedding_models --> chunk_embeddings
  budget_periods --> usage_reservations
  usage_reservations --> usage_ledger
  schedules --> schedule_occurrences
```
跨域引用：
- `reports` → `documents`
- `reports` → `contents`
- `search_chunks` → `document_versions`
- `search_chunks` → `source_anchors`
- `usage_reservations` → `agent_runs`
- `usage_reservations` → `tool_calls`
- `schedule_occurrences` → `tasks`
- `version_evidence` → `document_versions`
- `version_evidence` → `evidence`
- `stage_reuse` → `document_versions`
- `export_runs` → `tasks`
