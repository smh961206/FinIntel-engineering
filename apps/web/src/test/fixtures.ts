import type { components } from "../api/schema";

type Schemas = components["schemas"];

export const sessionFixture: Schemas["Session"] = {
  authenticated: true,
  password_required: false,
  csrf_token: "test-csrf-token",
};

export const healthFixture: Schemas["Health"] = {
  status: "ok",
  components: [
    { name: "liveness", status: "ok" },
    { name: "database", status: "ok" },
    { name: "runtime", status: "mode:fake,capture:off,paid:off,remote:off" },
    { name: "business_runtime", status: "ready:fake" },
  ],
  at: "2026-12-14T00:00:00Z",
};

export const taskFixture: Schemas["Task"] = {
  id: "00000000-0000-4000-8000-000000000101",
  kind: "runtime.fake",
  content_id: null,
  state: "QUEUED",
  control: "none",
  reason: null,
  progress: null,
  attempt_no: 0,
  available_at: "2026-12-14T00:00:00Z",
  updated_at: "2026-12-14T00:00:00Z",
  revision: 0,
  result_version_ids: [],
  result_resource_url: null,
  missing_inputs: [],
  cancel_allowed: true,
};

export const credentialPageFixture: Schemas["CredentialPage"] = {
  items: [
    {
      platform: "bilibili",
      state: "valid",
      checked_at: "2026-12-14T00:00:00Z",
      display_name: "Fake B站测试账号",
      reusable: true,
      requires_scan: false,
      error_code: null,
    },
    {
      platform: "douyin",
      state: "expired",
      checked_at: "2026-12-13T22:00:00Z",
      display_name: "Fake 抖音测试账号",
      reusable: false,
      requires_scan: true,
      error_code: "AUTH_EXPIRED",
    },
  ],
  next_cursor: null,
};

export const externalServicesFixture: Schemas["ExternalServicesState"] = {
  a_share_provider: "hithink",
  scenes: [],
  scene_spend: [],
  catalog: [],
  providers: [],
  published: {
    revision: 0,
    published_at: null,
    state: "published",
    policy: {
      paused: false,
      disabled_provider_ids: [],
      scope: "authorized",
      scope_ids: [],
      daily_limit: null,
      monthly_limit: null,
    },
  },
  budget: {
    currency: "CNY",
    daily_limit: "0.00",
    monthly_limit: "0.00",
    day_spent: "0.00",
    month_spent: "0.00",
    day_reserved: "0.00",
    month_reserved: "0.00",
    revision: 0,
  },
};

export const deepSeekCredentialFixture: Schemas["ExternalSharedCredentialState"] = {
  published_revision: null,
  loaded_revision: null,
  published_at: null,
  credential_configured: false,
};

export const financialCredentialsFixture: Schemas["FinancialCredentialState"][] = [
  { provider: "hithink", revision: 0, published_at: null },
  { provider: "tushare", revision: 0, published_at: null },
  { provider: "longbridge", revision: 0, published_at: null },
];

export const snapshotFixture: Schemas["Snapshot"] = {
  epoch: "00000000-0000-4000-8000-000000000001",
  cursor: "10",
  creators: [],
  live_sessions: [],
  active_tasks: [taskFixture],
  budget: {
    currency: "CNY",
    daily_limit: "0.00",
    monthly_limit: "0.00",
    day_spent: "0.00",
    month_spent: "0.00",
    day_reserved: "0.00",
    month_reserved: "0.00",
    revision: 0,
  },
  storage: {
    total_bytes: 0,
    free_bytes: 0,
    media_bytes: 0,
    protected_bytes: 0,
    state: "not_available_in_m0_04",
  },
  unread_notifications: 0,
};
