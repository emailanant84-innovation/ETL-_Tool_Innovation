export const workStates = {
  todo: "To Do",
  in_progress: "In Progress",
  in_review: "In Review",
  ready_for_validation: "Ready for Validation",
  validating: "Validating",
  done: "Done",
  blocked: "Blocked",
};

export const taskStates = {
  todo: "To Do",
  in_progress: "In Progress",
  complete: "Complete",
};

export const subtaskKinds = {
  technical_requirement: "Technical Requirement",
  design: "Design",
  other: "Other",
};

export const stages = {
  engagement: "Engagement",
  script_plan: "Script Plan",
  script_review: "Script Review",
  script_execution: "Script Execution",
  script_findings: "Script Findings",
  final_review: "Final Review",
};

export const outcomes = { passed: "Passed", failed: "Failed", blocked: "Blocked" };

export type WorkState = keyof typeof workStates;
export type TaskState = keyof typeof taskStates;
export type SubtaskKind = keyof typeof subtaskKinds;
type Stage = keyof typeof stages;
type Outcome = keyof typeof outcomes;

type Item = { id: string; title: string; description: string };
export type WorkItem = Item & { status: WorkState };
export type CodeLink = {
  id: string;
  requirement_id: string;
  commit_sha: string;
  path: string;
  start_line: number;
  end_line: number;
  blob_sha256: string;
};
export type Subtask = WorkItem & { kind: SubtaskKind; code_links: CodeLink[] };
export type Story = WorkItem & { subtasks: Subtask[] };
export type ValidationTask = {
  id: string;
  stage: Stage;
  status: TaskState;
  completion_note: string;
};
export type ScriptRuntime = "python" | "pyspark";
export type ScriptProgram = {
  runtime: ScriptRuntime;
  commit_sha: string;
  path: string;
  source_sha256: string;
  harness_sha256: string;
  image_id: string;
  submitted_by: string;
  approved_by: string | null;
  approved_at: string | null;
};
export type Script = {
  id: string;
  title: string;
  source: string;
  requirement_ids: string[];
  program: ScriptProgram | null;
};
export type Finding = Item & { status: TaskState };
export type Feature = WorkItem & {
  stories: Story[];
  validation_epic: { id: string; tasks: ValidationTask[] };
  scripts: Script[];
  findings: Finding[];
};
export type Run = {
  id: string;
  script_id: string;
  script_title: string;
  outcome: Outcome;
  notes: string;
  created_at: string;
};

export type Requirement = Subtask & { storyTitle: string };

export function requirementsOf(feature: Feature): Requirement[] {
  return feature.stories.flatMap((story) =>
    story.subtasks
      .filter((subtask) => subtask.kind === "technical_requirement")
      .map((subtask) => ({ ...subtask, storyTitle: story.title })),
  );
}

export const sessionExpired = "workbench-session-expired";
let csrfToken: string | null = null;

export function setCsrfToken(token: string | null) {
  csrfToken = token;
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function api<T>(path: string, method = "GET", payload?: object): Promise<T> {
  const file = payload instanceof File;
  const headers = new Headers();
  if (payload) headers.set("Content-Type", file ? "text/csv" : "application/json");
  if (csrfToken && method !== "GET") headers.set("X-CSRF-Token", csrfToken);
  const response = await fetch("/api" + path, {
    method,
    headers,
    body: file ? payload : payload ? JSON.stringify(payload) : undefined,
  });
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth/")) {
      window.dispatchEvent(new Event(sessionExpired));
    }
    const error = await response.json().catch(() => null);
    const detail = error?.detail;
    const message = Array.isArray(detail) ? detail.map((issue) => issue.msg).join(" ") : detail;
    throw new ApiError(typeof message === "string" ? message : "Could not complete the request.", response.status);
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}
