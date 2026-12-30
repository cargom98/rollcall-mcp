export type Status = "pending" | "active" | "rejected" | "retired";
export type DataClass =
  | "public"
  | "personal"
  | "family"
  | "financial"
  | "health"
  | "business_confidential"
  | "credentials_access";
export type Role = "connector" | "admin";
export type Scope = "agent" | "admin:read" | "admin:manage";

export type AuthProps = {
  scope: Scope;
  subject: string;
  via: "oauth" | "static";
  adminAgentId?: string | null;
};

export type Routine = { name: string; schedule: string };

export type AgentRecord = {
  agent_id: string;
  name: string;
  purpose: string;
  owner: string;
  section: string;
  connectors: string[];
  accounts: string[];
  routines: Routine[];
  data_classes: DataClass[];
  can_send_external: boolean;
  can_spend: boolean;
  review_by: string;
  status: Status;
  registered_at: string;
  updated_at: string;
  last_heartbeat: string;
  example_requests: string[];
  keywords: string[];
  does_not_handle: string[];
};
