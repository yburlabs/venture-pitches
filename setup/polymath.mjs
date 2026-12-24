// Sets up the product "Venture pitches" in a self-hosted Polymath: eight scopes on one GitHub repository, each on full autopilot.
//   node setup/polymath.mjs
// It asks for two tokens at the terminal without showing them, sends them only to GitHub (a check) and to your Polymath, and
// writes them nowhere. A second run adds what is missing and keeps the rest.
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { pathToFileURL } from "node:url";

const PRODUCT = "Venture pitches";
const MCP_NAME = "polymath-selfhosted";
const PROJECT = "yburlabs/venture-pitches";
const GITHUB = "https://api.github.com";
const CLIENT = "pitches";
const AGENT = "Agent hub";
const AI = "setup-claude-token";
export const SCOPES = {
  ideas: "Придумать идею и быстро отсеять",
  market: "Рынок: расчёт снизу и сверху",
  competitors: "Конкуренты, замены и «ничего не делать»",
  customers: "Боль клиента и проверка спроса",
  "go-to-market": "Кто платит, канал, вехи",
  finance: "Модель, сценарии и риски",
  audit: "Независимая проверка фактов",
  committee: "Голоса, решение и экран питча",
};
const STAGES = ["prompt_editing", "request_preparation", "task_decomposition", "task_classification", "implementation", "review", "merge_branch", "resolve_conflicts", "fix_red_ci", "address_review_comments"];
const WORKSPACE = {
  size: "medium",
  base: { dockerfile: "workspace/Dockerfile", context: "workspace", target: null },
  environment: [],
  files: [],
  prepareScript: null,
  checks: [{ name: "plans", command: "python3 tools/plan.py check", timeoutMinutes: 5 }],
  selectedServices: [],
};
const every = (who) => Object.fromEntries(["A", "B", "C", "D"].map((k) => [k, { who, agentId: null }]));
const AUTOPILOT = {
  custom: true,
  transitions: {
    decomposition: { mode: "auto" },
    estimation: { mode: "auto" },
    development: { classes: every("auto") },
    mergeRequest: { classes: every("auto") },
    nothingToChange: { classes: every("auto") },
  },
};
const list = (body) => (Array.isArray(body) ? body : (body?.items ?? []));
const writable = (item) => Object.fromEntries(Object.entries(item).filter(([key]) => !key.endsWith("Set")));

/** Sets up every scope; `http(method, path, body, bearer)` answers {status, body}. Returns the scope ids by name. */
export async function setUp({ http, admin, model, graphs, githubToken, claudeToken, say = console.log }) {
  const login = await http("POST", "/auth/login", admin);
  if (login.status !== 200) throw new Error(`Polymath не принял вход администратора (${login.status})`);
  const { token: bearer, user } = login.body;
  const call = async (method, path, body) => {
    const answer = await http(method, path, body, bearer);
    if (answer.status >= 300) throw new Error(`Polymath ответил ${answer.status} на ${method} ${path}: ${JSON.stringify(answer.body).slice(0, 300)}`);
    return answer.body;
  };
  const products = [];
  for (let page = 1; ; page++) {
    const found = list(await call("GET", `/products?page=${page}&pageSize=100`));
    products.push(...found);
    if (found.length < 100) break;
  }
  const product = products.find((p) => p.name === PRODUCT) ?? (await call("POST", "/products", { name: PRODUCT, ownerId: user.id, description: "Агенты придумывают, исследуют, считают и защищают бизнес-идеи." }));
  const scopes = list(await call("GET", `/products/${product.id}/scopes`));
  const ids = {};
  for (const [name, description] of Object.entries(SCOPES)) {
    const scope = scopes.find((s) => s.name === name) ?? (await call("POST", `/products/${product.id}/scopes`, { name, description, scopeAdministratorId: user.id }));
    const at = `/scopes/${scope.id}`;
    ids[name] = scope.id;

    const settings = await call("GET", `${at}/settings`);
    const update = {};
    let connection = (settings.gitlab ?? []).find((c) => c.source === "github" && c.groupProjectPath === PROJECT);
    if (!connection?.accessTokenSet) {
      const others = (settings.gitlab ?? []).filter((c) => c !== connection).map(writable);
      connection = { ...(connection ? writable(connection) : { id: "venture-pitches", name: CLIENT, enabled: true, source: "github", instanceUrl: GITHUB, groupProjectPath: PROJECT, defaultBranch: "main" }), accessToken: githubToken };
      update.gitlab = [...others, connection];
    }
    const ai = settings.aiToolApi ?? [];
    let subscription = ai.find((c) => c.credentialKind === "claude_subscription_token" && c.apiKeySet);
    if (!subscription) {
      subscription = { id: AI, name: "Claude Code subscription", enabled: true, provider: "claude", credentialKind: "claude_subscription_token", apiKey: claudeToken, model };
      update.aiToolApi = [...ai.filter((c) => c.id !== AI).map(writable), subscription];
    }
    const clients = settings.clients?.items ?? [];
    let client = clients.find((c) => c.name === CLIENT);
    if (!client) update.clients = { items: [...clients.map(({ workspace, ...rest }) => rest), { name: CLIENT, repositoryInstanceId: connection.id, databaseInstanceId: null }] };
    if (Object.keys(update).length > 0) await call("PUT", `${at}/settings`, update);
    if (!client?.workspace) await call("PUT", `${at}/clients/workspace`, { client: CLIENT, workspace: WORKSPACE });
    const reached = await call("POST", `${at}/gitlab/test?integrationId=${encodeURIComponent(connection.id)}`);
    if (reached.ok === false) throw new Error(`${name}: GitHub не принял подключение: ${reached.detail}`);

    let agent = list(await call("GET", `${at}/ai-agents`)).find((a) => a.name === AGENT);
    agent ??= await call("POST", `${at}/ai-agents`, { name: AGENT, description: "Выполняет шаги агента в процессах скоупа.", gitlabInstanceIds: [connection.id], aiToolApiInstanceIds: [subscription.id], capabilities: STAGES });
    if (!(agent.repositoryAccess ?? []).some((a) => a.instanceId === connection.id && a.tokenSet)) {
      // The api knows one provider word for every forge; the connection itself says it is GitHub.
      await call("PATCH", `/ai-agents/${agent.id}`, { repositoryAccess: [{ instanceId: connection.id, provider: "gitlab", token: githubToken }] });
    }
    const pushes = list(await call("POST", `/ai-agents/${agent.id}/repository-access/test`)).find((a) => a.instanceId === connection.id);
    if (pushes && !pushes.ok) throw new Error(`${name}: агент не может писать в репозиторий: ${pushes.detail}`);
    const ready = await call("GET", `/ai-agents/${agent.id}/readiness?for=processes`);
    if (!ready.ready) throw new Error(`${name}: агент не готов: ${ready.problems.join(" ")}`);

    const processes = await call("GET", `${at}/process-settings`);
    if (!processes.enabled) {
      for (const { processId, currentVersion } of processes.processes) if (currentVersion === null) await call("PUT", `${at}/processes/${processId}`, { graph: graphs[processId] });
      await call("PUT", `${at}/process-settings`, { enabled: true });
      await call("PUT", `${at}/autopilot`, AUTOPILOT);
    }
    say(`✓ ${name}`);
  }
  return ids;
}

function hidden(question) {
  return new Promise((done, fail) => {
    const { stdin, stdout } = process;
    if (!stdin.isTTY) return fail(new Error("запусти в своём терминале: токены вводятся там"));
    stdout.write(question);
    stdin.setRawMode(true).resume().setEncoding("utf8");
    let value = "";
    const read = (chunk) => {
      for (const c of chunk) {
        if (c === "\u0003") process.exit(130);
        if (c === "\r" || c === "\n") {
          stdin.off("data", read).setRawMode(false).pause();
          stdout.write("\n");
          return done(value.trim());
        }
        value = c === "\u007f" ? value.slice(0, -1) : value + c;
      }
    };
    stdin.on("data", read);
  });
}

async function main() {
  const home = process.env.SELFHOSTED_HOME || `${homedir()}/.polymath-selfhosted`;
  if (!existsSync(`${home}/selfhosted.env`)) throw new Error(`нет self-hosted Polymath в ${home}`);
  const env = readFileSync(`${home}/selfhosted.env`, "utf8");
  const setting = (name) => env.match(new RegExp(`^${name}=(.*)$`, "m"))?.[1].trim() ?? "";
  const host = setting("SELFHOSTED_HOST");
  const base = `http://${host && host !== "0.0.0.0" ? host : "127.0.0.1"}:${setting("SELFHOSTED_API_PORT")}/api/v1`;
  const http = async (method, path, body, bearer) => {
    const answer = await fetch(base + path, { method, headers: { Accept: "application/json", "Content-Type": "application/json", ...(bearer ? { Authorization: `Bearer ${bearer}` } : {}) }, body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(60_000) });
    const text = await answer.text();
    try {
      return { status: answer.status, body: text ? JSON.parse(text) : undefined };
    } catch {
      return { status: answer.status, body: text.slice(0, 300) };
    }
  };
  // The processes as the installed engine itself draws them, so their version always fits.
  const print = 'import("/app/dist/rules/baselines.js").then(({BASELINES:b,BASELINE_PLACES:p})=>console.log(JSON.stringify(Object.fromEntries(Object.entries(b).map(([id,g])=>{const v=g();return [id,{...v,nodes:v.nodes.map((n,i)=>{const [x,y]=p[id]?.[n.id]??[i*340,480];return {...n,position:{x,y}}}),groups:[]}]})))))';
  const engine = `${setting("COMPOSE_PROJECT_NAME") || "polymath-selfhosted"}-process-engine-1`;
  const graphs = JSON.parse(execFileSync("docker", ["exec", engine, "node", "-e", print], { encoding: "utf8" }));
  const model = readFileSync(`${home}/repo/agent-hub/src/model/hub-model.ts`, "utf8").match(/HUB_MODEL = "([^"]+)"/)[1];

  const githubToken = await hidden(`Токен GitHub для ${PROJECT} (не отображается): `);
  const repo = await fetch(`${GITHUB}/repos/${PROJECT}`, { headers: { Authorization: `Bearer ${githubToken}`, "User-Agent": "polymath-setup" } });
  if (!repo.ok || !(await repo.json()).permissions?.push) throw new Error(`GitHub: у токена нет записи в ${PROJECT}`);
  const claudeToken = await hidden("Токен из `claude setup-token` (не отображается): ");
  if (!claudeToken) throw new Error("пустой токен Claude");

  const admin = { email: setting("MCP_SERVICE_EMAIL") || "admin@polymath.local", password: setting("MCP_SERVICE_PASSWORD") || "polymath-dev" };
  await setUp({ http, admin, model, graphs, githubToken, claudeToken });
  // One connection for every product and scope: the person signs in through the browser, no token is kept here.
  const mcp = `https://${host && host !== "0.0.0.0" ? host : "127.0.0.1"}:${setting("SELFHOSTED_EDGE_PORT")}/mcp`; // the sign-in page is on this address
  const known = JSON.parse(existsSync(`${homedir()}/.claude.json`) ? readFileSync(`${homedir()}/.claude.json`, "utf8") : "{}").mcpServers ?? {};
  if (!known[MCP_NAME]) execFileSync("claude", ["mcp", "add", "--scope", "user", "--transport", "http", MCP_NAME, mcp], { stdio: "ignore" });
  console.log(`✓ MCP ${MCP_NAME}`);
  console.log(`Готово. Один раз войди: claude mcp login ${MCP_NAME}. Затем открой Claude Code в папке этого репозитория.`);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) main().catch((error) => { console.error(`Ошибка: ${error.message}`); process.exitCode = 1; });
