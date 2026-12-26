export const queryKeys = {
  session: ["session"] as const,
  health: ["health"] as const,
  notifications: ["notifications"] as const,
  notificationHealth: ["notifications", "health"] as const,
  credentials: ["credentials"] as const,
  liveMonitors: ["live", "monitors"] as const,
  snapshot: ["snapshot"] as const,
  tasks: ["tasks"] as const,
  task: (id: string) => ["task", id] as const,
  attempts: (id: string) => ["task-attempts", id] as const,
};
