import { useResource } from "./useResource";

type McpCatalog = {
  protocol: string;
  protocol_version: string;
  latest_protocol_version?: string;
  server: { name: string; version: string };
  resources: { uri: string; name: string; description?: string; mimeType?: string }[];
  tools_by_role: Record<string, { name: string; description?: string; inputSchema?: Record<string, unknown> }[]>;
};

export function DiagnosticsView() {
  const { value, error } = useResource<{ services: Record<string, string>; mcp_catalog?: McpCatalog; requests: Record<string, unknown>[]; agent_runs: Record<string, unknown>[]; tool_logs: Record<string, unknown>[]; audit: Record<string, unknown>[]; commands: Record<string, unknown>[] }>("/api/diagnostics");
  const catalog = value?.mcp_catalog;
  const resources = catalog?.resources ?? [];
  const roleEntries = Object.entries(catalog?.tools_by_role ?? {});
  return <section className="system-view"><div className="breadcrumb">家庭管理　›　診斷</div><h1>系統診斷</h1><p className="system-intro">本機服務狀態與最近操作紀錄。</p>{error && <div className="service-warning">{error}</div>}<div className="system-cards">{Object.entries(value?.services ?? {}).map(([key, val]) => <article className="system-card" key={key}><span>{key}</span><strong className="diagnostic-value">{val}</strong></article>)}</div>{catalog && <details className="diagnostic-section"><summary>MCP 協定目錄（Resources &amp; Role-Scoped Tools：{resources.length} Resources / {roleEntries.length} Roles）</summary><div className="mcp-catalog"><p className="fine-print">Server：{catalog.server.name} v{catalog.server.version} · 協定版本：{catalog.protocol_version}{catalog.latest_protocol_version ? `（SDK 最新支援 ${catalog.latest_protocol_version}）` : ""}</p><div className="mcp-block"><h3>MCP Resources</h3><ul>{resources.map(res => <li key={res.uri}><code>{res.uri}</code> — {res.description || res.name}</li>)}</ul></div><div className="mcp-block"><h3>Role-Scoped MCP Tools</h3><div className="mcp-role-grid">{roleEntries.map(([role, tools]) => <div className="mcp-role-card" key={role}><strong>{role}（{tools.length}）</strong>{tools.length === 0 ? <p className="fine-print">無直接控制工具（僅負責指令執行與狀態回報）</p> : <ul>{tools.map(tool => <li key={tool.name}><code>{tool.name}</code>：{tool.description || ""}</li>)}</ul>}</div>)}</div></div></div></details>}{([ ["設備命令", value?.commands], ["助理工作", value?.agent_runs], ["工具紀錄", value?.tool_logs], ["操作稽核", value?.audit], ["請求佇列", value?.requests] ] as [string, Record<string, unknown>[] | undefined][]).map(([title, rows]) => <details className="diagnostic-section" key={title}><summary>{title}（{rows?.length ?? 0}）</summary><pre>{JSON.stringify(rows ?? [], null, 2)}</pre></details>)}</section>;
}
