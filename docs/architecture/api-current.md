# API 当前注册清单

由[契约测试](../../backend/tests/test_openapi_contract.py)按启动配置生成。参见[更新方式与限制](api-endpoints.md)，勿手改。路径省略 `/api/v1`。

契约共 191 项操作，其中 114 项已注册。无授权通道时 Fake 模式注册 105 项（含测试专用），其他模式注册 99 项。指定授权通道时统一注册 110 项。

注册仅说明路由存在。权限、参数支持、服务部署和业务验收另行核实。

## 所有模式共有（99）

- `DELETE /accounts/{account_id}` · `unlinkAccount`
- `PATCH /accounts/{account_id}` · `updateAccount`
- `POST /accounts/{account_id}/room-binding/refresh` · `refreshRoomBinding`
- `GET /contents/{content_id}/live-summary` · `getLiveSummary`
- `GET /contents/{content_id}/timeline` · `getTimeline`
- `GET /contents/{content_id}/transcript` · `getTranscriptSegments`
- `GET /creators` · `listCreators`
- `POST /creators` · `createCreator`
- `POST /creators/from-profile` · `addCreatorFromProfile`
- `POST /creators/from-profile/preview` · `previewCreatorProfile`
- `DELETE /creators/{creator_id}` · `archiveCreator`
- `GET /creators/{creator_id}` · `getCreator`
- `PATCH /creators/{creator_id}` · `updateCreator`
- `GET /creators/{creator_id}/accounts` · `listAccounts`
- `POST /creators/{creator_id}/accounts` · `bindAccount`
- `POST /creators/{creator_id}/accounts/{account_id}/replace` · `replaceAccount`
- `POST /creators/{creator_id}/accounts/{account_id}/replace/preview` · `previewAccountReplacement`
- `PUT /creators/{creator_id}/after-live` · `setAfterLive`
- `PATCH /creators/{creator_id}/live-platform` · `setLivePlatform`
- `GET /external-services` · `getExternalServices`
- `GET /external-services/deepseek-credential` · `getDeepSeekCredential`
- `POST /external-services/deepseek-credential` · `publishDeepSeekCredential`
- `POST /external-services/drafts` · `saveExternalServiceDraft`
- `POST /external-services/drafts/{revision}/discard` · `discardExternalServiceDraft`
- `POST /external-services/drafts/{revision}/publish` · `publishExternalServiceDraft`
- `GET /external-services/financial-credentials` · `getFinancialCredentials`
- `POST /external-services/financial-credentials` · `publishFinancialCredential`
- `GET /external-services/runtime-config` · `getExternalRuntimeConfig`
- `POST /external-services/runtime-config/{service_key}` · `publishExternalRuntimeConfig`
- `GET /external-services/usage` · `listExternalServiceUsage`
- `GET /external-services/versions` · `listExternalServiceVersions`
- `POST /external-services/versions` · `publishExternalServicePolicy`
- `POST /external-services/versions/{revision}/rollback` · `rollbackExternalServicePolicy`
- `GET /glossary` · `getGlossary`
- `GET /glossary/versions` · `listGlossaryVersions`
- `POST /glossary/versions` · `createGlossaryVersion`
- `GET /glossary/versions/{id}` · `getGlossaryVersion`
- `POST /glossary/versions/{id}/discard` · `discardGlossaryDraft`
- `POST /glossary/versions/{id}/publish` · `publishGlossary`
- `POST /glossary/versions/{id}/rollback` · `rollbackGlossary`
- `GET /health` · `getHealth`
- `GET /live-monitors` · `listLiveMonitors`
- `GET /live-sessions` · `listLive`
- `DELETE /live-sessions/{session_id}` · `deleteLiveRecord`
- `GET /live-sessions/{session_id}` · `getLive`
- `GET /live-sessions/{session_id}/archive-hls/{program_id}/index.m3u8` · `readArchivePlaylist`
- `GET /live-sessions/{session_id}/archive-hls/{program_id}/{sequence}.ts` · `readArchivePart`
- `GET /live-sessions/{session_id}/bookmarks` · `listLiveBookmarks`
- `PUT /live-sessions/{session_id}/bookmarks` · `updateLiveBookmarks`
- `GET /live-sessions/{session_id}/cleanup-preview` · `previewLiveCleanup`
- `GET /live-sessions/{session_id}/hls/{run_id}/index.m3u8` · `readLivePlaylist`
- `GET /live-sessions/{session_id}/hls/{run_id}/{sequence}.ts` · `readLivePart`
- `GET /live-sessions/{session_id}/playback` · `getLivePlayback`
- `GET /live-sessions/{session_id}/playback/{segment_id}` · `readLiveClip`
- `GET /live-sessions/{session_id}/polls` · `listLivePolls`
- `GET /live-sessions/{session_id}/recording-stop` · `getRecordingStopState`
- `PUT /live-sessions/{session_id}/recording-stop` · `stopLiveRecording`
- `GET /notifications` · `listNotifications`
- `GET /notifications/health` · `getNotificationHealth`
- `POST /notifications/read-batches/prepare` · `prepareNotificationReadBatch`
- `GET /notifications/read-batches/receipt` · `getNotificationReadBatch`
- `POST /notifications/read-batches/{id}/apply` · `applyNotificationReadBatch`
- `GET /notifications/{id}` · `getNotificationsItem`
- `POST /notifications/{id}/read` · `readNotification`
- `POST /notifications/{id}/unread` · `unreadNotification`
- `GET /prompt-versions/{id}` · `getPromptVersion`
- `POST /prompt-versions/{id}/discard` · `discardPromptDraft`
- `POST /prompt-versions/{id}/publish` · `publishPrompt`
- `POST /prompt-versions/{id}/rollback` · `rollbackPrompt`
- `GET /prompts` · `listPrompts`
- `GET /prompts/{id}` · `getPromptsItem`
- `POST /prompts/{id}/preview` · `previewPrompt`
- `GET /prompts/{id}/runs` · `listPromptRuns`
- `GET /prompts/{id}/samples` · `listPromptSamples`
- `GET /prompts/{id}/summary-history` · `listPromptSummaryHistory`
- `POST /prompts/{id}/test` · `testPrompt`
- `GET /prompts/{id}/tests` · `listPromptTests`
- `GET /prompts/{id}/versions` · `listPromptVersions`
- `POST /prompts/{id}/versions` · `createPromptDraft`
- `GET /session` · `getSession`
- `POST /session/login` · `login`
- `POST /session/logout` · `logout`
- `GET /snapshot` · `getSnapshot`
- `GET /stream` · `streamEvents`
- `GET /system/access` · `getSystemAccess`
- `GET /system/overview` · `getSystemOverview`
- `GET /system/platform-history` · `getPlatformHistory`
- `GET /system/runtime-settings` · `getRuntimeSettings`
- `POST /system/runtime-settings` · `publishRuntimeSetting`
- `GET /tasks` · `listTasks`
- `DELETE /tasks/{id}` · `deleteTaskRecord`
- `GET /tasks/{id}` · `getTasksItem`
- `GET /tasks/{id}/attempts` · `listAttempts`
- `POST /tasks/{id}/cancel` · `cancelTask`
- `PUT /tasks/{id}/exception-review` · `reviewTaskException`
- `POST /tasks/{id}/pause` · `pauseTask`
- `POST /tasks/{id}/rerun` · `rerunTask`
- `POST /tasks/{id}/resume` · `resumeTask`
- `GET /tasks/{id}/trace` · `getTaskTrace`

## 仅指定授权通道（11）

- `GET /accounts/{account_id}/avatar` · `getAccountAvatar`
- `POST /auth-sessions` · `startAuth`
- `GET /auth-sessions/verification` · `waitForVerification`
- `GET /auth-sessions/{session_id}` · `getAuth`
- `POST /auth-sessions/{session_id}/cancel` · `cancelAuth`
- `GET /auth-sessions/{session_id}/handoff` · `readHandoff`
- `POST /auth-sessions/{session_id}/handoff` · `submitHandoffPointer`
- `GET /auth-sessions/{session_id}/qr` · `getQr`
- `GET /credentials` · `listCredentials`
- `POST /credentials/{platform}/recheck` · `recheckCredential`
- `POST /credentials/{platform}/revoke` · `revokeCredential`

## 仅 Fake 且无授权通道（4）

- `POST /fake/ai-tasks` · `createFakeAITask`
- `GET /fake/credentials` · `listFakeCredentials`
- `POST /fake/credentials/{platform}` · `updateFakeCredential`
- `POST /fake/tasks` · `createFakeTask`

## 仅 Fake 集成测试，未纳入客户端契约（2）

- `POST /fake/tasks/{id}/pause`
- `POST /fake/tasks/{id}/resume`

## 仅有契约，当前所有模式均未注册（77）

- `POST /accounts/{account_id}/backfill` · `backfillAccount`
- `GET /anchors/{anchor_id}` · `getAnchor`
- `GET /backups` · `listBackups`
- `POST /backups` · `createBackup`
- `GET /backups/{id}` · `getBackupsItem`
- `GET /budget` · `getBudget`
- `PATCH /budget` · `updateBudget`
- `GET /claims` · `listClaims`
- `GET /claims/{id}` · `getClaimsItem`
- `GET /claims/{id}/verifications` · `listVerifications`
- `POST /claims/{id}/verify` · `verifyClaim`
- `GET /contents` · `listContents`
- `POST /contents/import` · `importContent`
- `GET /contents/{content_id}` · `getContent`
- `GET /contents/{content_id}/documents` · `listDocuments`
- `GET /contents/{content_id}/media` · `listMedia`
- `GET /conversations` · `listConversations`
- `POST /conversations` · `createConversation`
- `GET /conversations/{id}` · `getConversationsItem`
- `GET /conversations/{id}/messages` · `listMessages`
- `POST /conversations/{id}/messages` · `sendMessage`
- `GET /documents/{document_id}` · `getDocument`
- `POST /documents/{document_id}/revisions` · `reviseDocument`
- `GET /documents/{document_id}/versions` · `listVersions`
- `GET /duplicates` · `listDuplicates`
- `POST /duplicates/{review_id}/decision` · `decideDuplicate`
- `GET /events` · `listEvents`
- `GET /events/{id}` · `getEventsItem`
- `GET /evidence` · `listEvidence`
- `GET /evidence/{id}` · `getEvidenceItem`
- `GET /exports` · `listExports`
- `POST /exports` · `createExport`
- `GET /exports/{id}` · `getExportsItem`
- `GET /exports/{id}/file` · `downloadExport`
- `GET /intelligence` · `listIntelligence`
- `GET /intelligence/{id}` · `getIntelligenceItem`
- `POST /knowledge/search` · `searchKnowledge`
- `POST /live-sessions/{session_id}/reconnect` · `reconnectLive`
- `GET /media/{media_id}` · `getMedia`
- `POST /media/{media_id}/cleanup` · `cleanupMedia`
- `GET /media/{media_id}/file` · `readMedia`
- `PATCH /media/{media_id}/pin` · `pinMedia`
- `GET /media/{media_id}/playlist` · `getPlaylist`
- `GET /media/{media_id}/segments/{segment_id}` · `readHlsSegment`
- `GET /merges/{merge_id}` · `getMerge`
- `POST /merges/{merge_id}/undo` · `undoMerge`
- `GET /predictions` · `listPredictions`
- `GET /predictions/{id}` · `getPredictionsItem`
- `POST /predictions/{id}/check` · `checkPrediction`
- `GET /providers` · `listProviders`
- `POST /providers` · `createProvider`
- `GET /providers/{id}` · `getProvidersItem`
- `PATCH /providers/{id}` · `updateProvider`
- `POST /providers/{id}/test` · `testProvider`
- `GET /publications` · `listPublications`
- `GET /publications/{publication_id}` · `getPublication`
- `GET /reports` · `listReports`
- `POST /reports` · `createReport`
- `GET /reports/{id}` · `getReportsItem`
- `GET /research-runs/{id}` · `getResearch`
- `POST /research-runs/{id}/pause` · `pauseResearch`
- `POST /research-runs/{id}/resume` · `resumeResearch`
- `POST /restore` · `restoreBackup`
- `GET /schedules` · `listSchedules`
- `GET /schedules/{id}` · `getSchedulesItem`
- `PATCH /schedules/{id}` · `updateSchedule`
- `GET /settings` · `listSettings`
- `GET /settings/{key}` · `getSetting`
- `PATCH /settings/{key}` · `updateSetting`
- `GET /storage` · `getStorage`
- `POST /storage/cleanup` · `runCleanup`
- `GET /usage` · `listUsage`
- `GET /usage/{id}` · `getUsageItem`
- `GET /verifications/{id}` · `getVerification`
- `GET /versions/{version_id}` · `getVersion`
- `GET /views` · `listViews`
- `GET /views/{id}` · `getViewsItem`
