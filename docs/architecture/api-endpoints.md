# REST endpoint inventory V0.5 (proposal)

Base `/api/v1`. `openapi.yaml` 为机器契约；DTO 为业务投影，不是表字段的直接序列化。

| Method | Path | Operation | Domain | Response | Body | Status |
|---|---|---|---|---|---|---|
| GET | /health | getHealth | system | Health | — | 200 |
| GET | /session | getSession | auth | Session | — | 200 |
| POST | /session/login | login | auth | Session | Login | 200 |
| POST | /session/logout | logout | auth | Ack | — | 200 |
| GET | /snapshot | getSnapshot | events | Snapshot | — | 200 |
| GET | /creators | listCreators | creators | CreatorPage | — | 200 |
| POST | /creators | createCreator | creators | Creator | CreatorWrite | 200 |
| GET | /creators/{creator_id} | getCreator | creators | Creator | — | 200 |
| PATCH | /creators/{creator_id} | updateCreator | creators | Creator | CreatorPatch | 200 |
| GET | /creators/{creator_id}/accounts | listAccounts | creators | AccountPage | — | 200 |
| POST | /creators/{creator_id}/accounts | bindAccount | creators | Account | AccountWrite | 200 |
| PATCH | /accounts/{account_id} | updateAccount | creators | Account | AccountPatch | 200 |
| POST | /accounts/{account_id}/backfill | backfillAccount | creators | Accepted | Backfill | 202 |
| GET | /credentials | listCredentials | auth | CredentialPage | — | 200 |
| POST | /auth-sessions | startAuth | auth | AuthSession | AuthStart | 200 |
| GET | /auth-sessions/{session_id} | getAuth | auth | AuthSession | — | 200 |
| POST | /auth-sessions/{session_id}/cancel | cancelAuth | auth | Ack | — | 200 |
| GET | /auth-sessions/{session_id}/qr | getQr | auth | stream | — | 200 |
| GET | /live-sessions | listLive | live | LiveSessionPage | — | 200 |
| GET | /live-sessions/{session_id} | getLive | live | LiveSession | — | 200 |
| GET | /live-sessions/{session_id}/playback | getLivePlayback | live | LivePlayback | — | 200 |
| GET | /live-sessions/{session_id}/playback/{segment_id} | readLiveClip | live | stream | — | 200 |
| POST | /live-sessions/{session_id}/reconnect | reconnectLive | live | Accepted | — | 202 |
| GET | /contents | listContents | contents | ContentPage | — | 200 |
| POST | /contents/import | importContent | contents | Accepted | ImportRequest | 202 |
| GET | /contents/{content_id} | getContent | contents | Content | — | 200 |
| GET | /publications | listPublications | contents | PublicationPage | — | 200 |
| GET | /publications/{publication_id} | getPublication | contents | Publication | — | 200 |
| GET | /duplicates | listDuplicates | contents | DuplicateReviewPage | — | 200 |
| POST | /duplicates/{review_id}/decision | decideDuplicate | contents | Accepted | DuplicateDecision | 202 |
| POST | /merges/{merge_id}/undo | undoMerge | contents | Accepted | — | 202 |
| GET | /contents/{content_id}/documents | listDocuments | documents | DocumentPage | — | 200 |
| GET | /documents/{document_id} | getDocument | documents | Document | — | 200 |
| GET | /documents/{document_id}/versions | listVersions | documents | DocumentVersionPage | — | 200 |
| GET | /versions/{version_id} | getVersion | documents | DocumentVersion | — | 200 |
| POST | /documents/{document_id}/revisions | reviseDocument | documents | DocumentVersion | RevisionWrite | 200 |
| GET | /anchors/{anchor_id} | getAnchor | documents | Anchor | — | 200 |
| GET | /contents/{content_id}/media | listMedia | media | MediaPage | — | 200 |
| GET | /media/{media_id} | getMedia | media | Media | — | 200 |
| PATCH | /media/{media_id}/pin | pinMedia | media | Media | Pin | 200 |
| POST | /media/{media_id}/cleanup | cleanupMedia | media | Accepted | — | 202 |
| GET | /media/{media_id}/file | readMedia | media | stream | — | 200 |
| GET | /media/{media_id}/playlist | getPlaylist | media | stream | — | 200 |
| GET | /intelligence | listIntelligence | intelligence | IntelligencePage | — | 200 |
| GET | /intelligence/{id} | getIntelligenceItem | intelligence | Intelligence | — | 200 |
| GET | /events | listEvents | intelligence | EventPage | — | 200 |
| GET | /events/{id} | getEventsItem | intelligence | Event | — | 200 |
| GET | /claims | listClaims | intelligence | ClaimPage | — | 200 |
| GET | /claims/{id} | getClaimsItem | intelligence | Claim | — | 200 |
| GET | /evidence | listEvidence | intelligence | EvidencePage | — | 200 |
| GET | /evidence/{id} | getEvidenceItem | intelligence | Evidence | — | 200 |
| GET | /views | listViews | views | ViewPage | — | 200 |
| GET | /views/{id} | getViewsItem | views | View | — | 200 |
| GET | /predictions | listPredictions | views | PredictionPage | — | 200 |
| GET | /predictions/{id} | getPredictionsItem | views | Prediction | — | 200 |
| GET | /reports | listReports | reports | ReportPage | — | 200 |
| POST | /reports | createReport | reports | Accepted | ReportRequest | 202 |
| GET | /reports/{id} | getReportsItem | reports | Report | — | 200 |
| GET | /tasks | listTasks | tasks | TaskPage | — | 200 |
| GET | /tasks/{id} | getTasksItem | tasks | Task | — | 200 |
| GET | /conversations | listConversations | research | ConversationPage | — | 200 |
| POST | /conversations | createConversation | research | Conversation | ConversationWrite | 200 |
| GET | /conversations/{id} | getConversationsItem | research | Conversation | — | 200 |
| GET | /prompts | listPrompts | prompts | TemplatePage | — | 200 |
| GET | /prompts/{id} | getPromptsItem | prompts | Template | — | 200 |
| GET | /providers | listProviders | settings | ProviderPage | — | 200 |
| POST | /providers | createProvider | settings | Provider | ProviderWrite | 200 |
| GET | /providers/{id} | getProvidersItem | settings | Provider | — | 200 |
| PATCH | /providers/{id} | updateProvider | settings | Provider | ProviderWrite | 200 |
| GET | /schedules | listSchedules | settings | SchedulePage | — | 200 |
| GET | /schedules/{id} | getSchedulesItem | settings | Schedule | — | 200 |
| PATCH | /schedules/{id} | updateSchedule | settings | Schedule | ScheduleWrite | 200 |
| GET | /usage | listUsage | settings | UsagePage | — | 200 |
| GET | /usage/{id} | getUsageItem | settings | Usage | — | 200 |
| GET | /backups | listBackups | settings | BackupPage | — | 200 |
| POST | /backups | createBackup | settings | Accepted | — | 202 |

> ADR-016/ADR-027/ADR-029/M1-01：现有 `GET/POST /creators/{creator_id}/accounts` 与
> `PATCH /accounts/{account_id}` 将在实现时扩展直播间绑定 DTO 和并发版本字段。
> 抖音账号响应先保存 `sec_uid` 和数字主播 UID，开播状态按数字 UID 单独轮询；
> 只在开播后通过当次 `provider_room_id` 的 reflow 响应解析长期 `web_rid`。
> 结构完整且目标 UID 缺失映射 `OFFLINE`；空 `data`、结构损坏或异常保持 `UNKNOWN`。
> `OFFLINE/UNKNOWN` 不得清空已有 `web_rid` 或回滚绑定。`openapi.yaml` 尚未修改，
> 当前端点清单不代表房间绑定接口已经实现。
| GET | /backups/{id} | getBackupsItem | settings | Backup | — | 200 |
| GET | /exports | listExports | exports | ExportPage | — | 200 |
| POST | /exports | createExport | exports | Accepted | Selection | 202 |
| GET | /exports/{id} | getExportsItem | exports | Export | — | 200 |
| GET | /notifications | listNotifications | system | NotificationPage | — | 200 |
| GET | /notifications/{id} | getNotificationsItem | system | Notification | — | 200 |
| POST | /claims/{id}/verify | verifyClaim | intelligence | Accepted | VerifyRequest | 202 |
| GET | /claims/{id}/verifications | listVerifications | intelligence | VerificationPage | — | 200 |
| GET | /verifications/{id} | getVerification | intelligence | Verification | — | 200 |
| POST | /predictions/{id}/check | checkPrediction | views | Accepted | — | 202 |
| POST | /knowledge/search | searchKnowledge | knowledge | SearchHitPage | SearchRequest | 200 |
| GET | /conversations/{id}/messages | listMessages | research | MessagePage | — | 200 |
| POST | /conversations/{id}/messages | sendMessage | research | Accepted | MessageWrite | 202 |
| GET | /research-runs/{id} | getResearch | research | Research | — | 200 |
| POST | /research-runs/{id}/pause | pauseResearch | research | Ack | — | 200 |
| POST | /research-runs/{id}/resume | resumeResearch | research | Ack | — | 200 |
| GET | /tasks/{id}/attempts | listAttempts | tasks | AttemptPage | — | 200 |
| POST | /tasks/{id}/cancel | cancelTask | tasks | Ack | — | 200 |
| POST | /tasks/{id}/rerun | rerunTask | tasks | Accepted | Rerun | 202 |
| GET | /prompts/{id}/versions | listPromptVersions | prompts | PromptVersionPage | — | 200 |
| POST | /prompts/{id}/versions | createPromptDraft | prompts | PromptVersion | PromptWrite | 200 |
| GET | /prompt-versions/{id} | getPromptVersion | prompts | PromptVersion | — | 200 |
| POST | /prompt-versions/{id}/publish | publishPrompt | prompts | Ack | — | 200 |
| POST | /prompts/{id}/test | testPrompt | prompts | Accepted | PromptTest | 202 |
| POST | /prompt-versions/{id}/rollback | rollbackPrompt | prompts | Ack | — | 200 |
| POST | /providers/{id}/test | testProvider | settings | Accepted | — | 202 |
| GET | /budget | getBudget | settings | Budget | — | 200 |
| PATCH | /budget | updateBudget | settings | Budget | BudgetWrite | 200 |
| GET | /storage | getStorage | settings | Storage | — | 200 |
| POST | /storage/cleanup | runCleanup | settings | Accepted | — | 202 |
| POST | /restore | restoreBackup | settings | Accepted | RestoreRequest | 202 |
| GET | /exports/{id}/file | downloadExport | exports | stream | — | 200 |
| POST | /notifications/{id}/read | readNotification | system | Ack | — | 200 |
| GET | /settings | listSettings | settings | SettingPage | — | 200 |
| GET | /settings/{key} | getSetting | settings | Setting | — | 200 |
| PATCH | /settings/{key} | updateSetting | settings | Setting | SettingWrite | 200 |
| POST | /credentials/{platform}/revoke | revokeCredential | auth | Ack | — | 200 |
| GET | /stream | streamEvents | events | stream | — | 200 |
| PATCH | /creators/{creator_id}/live-platform | setLivePlatform | creators | Creator | LivePlatformWrite | 200 |
| GET | /contents/{content_id}/transcript | getTranscriptSegments | documents | TranscriptSegmentPage | — | 200 |
| GET | /contents/{content_id}/timeline | getTimeline | documents | Timeline | — | 200 |
| GET | /merges/{merge_id} | getMerge | contents | MergeOperation | — | 200 |
| GET | /glossary | getGlossary | prompts | Glossary | — | 200 |
| GET | /glossary/versions | listGlossaryVersions | prompts | GlossaryHistory | — | 200 |
| POST | /glossary/versions | createGlossaryVersion | prompts | Glossary | GlossaryWrite | 200 |
| GET | /glossary/versions/{id} | getGlossaryVersion | prompts | Glossary | — | 200 |
| POST | /glossary/versions/{id}/publish | publishGlossary | prompts | Ack | — | 200 |
| GET | /media/{media_id}/segments/{segment_id} | readHlsSegment | media | stream | — | 200 |
