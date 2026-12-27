/* RepoPilot 前端：原生 JavaScript，无构建步骤。
 *
 * 安全约定：所有来自服务端（模型回答、代码、工具输出、文件内容）的文本一律通过 textContent 渲染，
 * 不把服务端文本拼进 HTML 标记。
 *
 * 状态约定：页面状态以服务端为准。任务、变更集的操作都先请求服务端，再用返回结果刷新界面；
 * 任务进行中按 after 增量轮询轨迹，直到服务端报告终止状态。
 */
(function () {
  "use strict";

  // ---------- 基础 ----------

  const app = document.getElementById("app");
  const toastEl = document.getElementById("toast");
  let toastTimer = null;

  function toast(message, kind) {
    toastEl.textContent = message;
    toastEl.className = "toast" + (kind ? " " + kind : "");
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toastEl.hidden = true), kind === "error" ? 6000 : 2500);
  }

  class ApiError extends Error {
    constructor(status, code, message, details) {
      super(message);
      this.status = status;
      this.code = code;
      this.details = details || {};
    }
  }

  async function request(method, url, body) {
    const response = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (response.status === 204) return null;
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const error = (data && data.error) || {};
      throw new ApiError(response.status, error.code, error.message || response.statusText, error.details);
    }
    return data;
  }
  const api = {
    get: (url) => request("GET", url),
    post: (url, body) => request("POST", url, body || {}),
    del: (url) => request("DELETE", url),
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (value !== null && value !== undefined) node.setAttribute(key, value);
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  const STATUS_LABELS = {
    pending: "等待确认",
    applied: "已应用",
    rejected: "已拒绝",
    rolled_back: "已恢复",
    failed: "失败",
    planning: "规划中",
    reasoning: "思考中",
    tool_executing: "执行工具",
    finalizing: "整理回答",
    done: "完成",
    timeout: "超时",
    cancelled: "已取消",
    max_steps: "步数达到上限",
    applied_: "已应用",
    restored: "已恢复",
    unchanged: "未变更",
    write_failed: "写入失败",
    restore_failed: "恢复失败",
    skipped_modified: "已被再次修改，跳过",
    backup_failed: "备份失败",
  };
  function statusBadge(status) {
    const kind = ["done", "applied", "rolled_back", "restored"].includes(status)
      ? "ok"
      : ["failed", "timeout", "max_steps", "write_failed", "restore_failed", "backup_failed"].includes(status)
        ? "bad"
        : ["cancelled", "rejected", "skipped_modified"].includes(status)
          ? "warn"
          : "";
    return el("span", { class: "badge " + kind, text: STATUS_LABELS[status] || status });
  }
  function describeError(error) {
    // 服务端的错误结构：{code, message, details}
    const details = error.details || {};
    if (details.files) {
      // 应用/恢复失败：file.status；过期拒绝：file.reason
      const describeFile = (f) => {
        const label = f.status ? STATUS_LABELS[f.status] || f.status : f.reason === "changed" ? "已变化" : f.reason === "not_found" ? "文件不存在" : f.reason || "";
        return `${f.path}（${label}${f.error ? "，" + f.error : ""}）`;
      };
      return error.message + "：" + details.files.map(describeFile).join("；");
    }
    if (details.dirty_paths) return error.message + "：" + details.dirty_paths.join("、");
    return error.message;
  }

  // ---------- 路由 ----------

  const state = {
    config: null,
    projects: [],
    project: null,
    tab: "files",
    selectedFile: null,
    conversations: [],
    conversation: null,
    messages: [],
    run: null,
    trace: [],
    pollToken: null,
    changesets: [],
    changeset: null,
    gitStatus: null,
  };

  function parseHash() {
    const hash = location.hash.replace(/^#/, "") || "/projects";
    const parts = hash.split("?")[0].split("/").filter(Boolean);
    const query = new URLSearchParams(hash.split("?")[1] || "");
    if (parts[0] === "projects" && parts[1]) {
      return { view: "project", projectId: Number(parts[1]), tab: parts[2] || "files", query };
    }
    return { view: "projects", query };
  }

  async function render() {
    const route = parseHash();
    stopPolling();
    app.replaceChildren();
    try {
      if (route.view === "projects") {
        await renderProjects();
      } else {
        await renderProject(route);
      }
    } catch (error) {
      app.append(el("div", { class: "panel bad", text: "加载失败：" + describeError(error) }));
    }
  }

  // ---------- 项目列表 ----------

  async function loadConfig() {
    state.config = await api.get("/api/config");
    const mode = document.getElementById("mode-badge");
    mode.textContent = "检索：" + (state.config.retrieval_mode === "hybrid" ? "混合（关键词 + 向量）" : "关键词");
    mode.title = "未配置 Embedding 时为关键词检索";
    const llm = document.getElementById("llm-badge");
    llm.textContent = state.config.llm_configured ? "模型：" + (state.config.llm_model || "已配置") : "模型：未配置（问答与任务不可用）";
    llm.className = "badge" + (state.config.llm_configured ? " ok" : " warn");
  }

  async function renderProjects() {
    const projects = await api.get("/api/projects");
    const form = el(
      "form",
      { class: "row", onsubmit: onImport },
      el("input", { type: "text", id: "root-path", placeholder: "本地仓库目录，例如 D:\\code\\my-project", required: true, class: "grow" }),
      el("label", { class: "check" }, el("input", { type: "checkbox", id: "trust" }), "允许运行 pytest / ruff"),
      el("button", { class: "primary", type: "submit", text: "导入并索引" })
    );
    const list = el("ul", { class: "list" });
    for (const project of projects) {
      const removeBtn = el("button", { class: "danger", text: "删除" });
      twoStepButton(removeBtn, () => removeProject(project), "再次点击以确认删除");
      list.append(
        el("li", { class: "project-card" },
          el("div", {},
            el("a", { href: `#/projects/${project.id}/files`, text: project.name }),
            el("div", { class: "small muted", text: `${project.root_path} · ${project.file_count} 个文件 · ${project.chunk_count} 个代码块` })
          ),
          el("div", { class: "row" },
            trustBadge(project.trust_code_execution),
            el("button", { class: "plain", onclick: () => toggleTrust(project), text: project.trust_code_execution ? "关闭运行测试" : "开启运行测试" }),
            el("button", { class: "plain", onclick: () => reindex(project), text: "重新索引" }),
            removeBtn
          )
        )
      );
    }
    app.append(
      el("div", { class: "panel" }, el("h2", { text: "导入仓库" }), form),
      el("div", { class: "panel" }, el("h2", { text: "已导入的项目" }), projects.length ? list : el("p", { class: "muted", text: "还没有导入任何项目。" }))
    );
  }

  async function onImport(event) {
    event.preventDefault();
    const root = document.getElementById("root-path").value.trim();
    const trust = document.getElementById("trust").checked;
    try {
      const project = await api.post("/api/projects", { root_path: root, trust_code_execution: trust });
      toast(`已导入 ${project.name}：${project.file_count} 个文件，${project.chunk_count} 个代码块`);
      location.hash = `#/projects/${project.id}/files`;
    } catch (error) {
      toast(describeError(error), "error");
    }
  }

  async function toggleTrust(project) {
    try {
      await api.post(`/api/projects/${project.id}/trust`, { trust_code_execution: !project.trust_code_execution });
      await render();
    } catch (error) {
      toast(describeError(error), "error");
    }
  }

  async function reindex(project) {
    try {
      const result = await api.post(`/api/projects/${project.id}/reindex`);
      const stats = result.stats;
      toast(`索引完成：新增 ${stats.added}，更新 ${stats.updated}，删除 ${stats.removed}，未变化 ${stats.unchanged}`);
      await render();
    } catch (error) {
      toast(describeError(error), "error");
    }
  }

  // 两步确认：首次点击只把按钮变为“再次点击确认”，5 秒内再次点击才真正执行。
  // 不用原生 confirm()，便于自动化验收，也让确认动作在页面内可见。
  function twoStepButton(button, action, confirmText) {
    const original = button.textContent;
    let armed = false;
    let timer = null;
    button.addEventListener("click", () => {
      if (!armed) {
        armed = true;
        button.textContent = confirmText;
        button.classList.add("armed");
        timer = setTimeout(() => {
          armed = false;
          button.textContent = original;
          button.classList.remove("armed");
        }, 5000);
        return;
      }
      clearTimeout(timer);
      armed = false;
      button.textContent = original;
      action();
    });
  }

  async function removeProject(project) {
    try {
      await api.del(`/api/projects/${project.id}`);
      toast(`已删除项目 ${project.name}（仓库文件未改动）`);
      await render();
    } catch (error) {
      toast(describeError(error), "error");
    }
  }

  // ---------- 项目工作台 ----------

  const TABS = [
    ["files", "文件"],
    ["chat", "代码问答"],
    ["agent", "任务分析"],
    ["changes", "修改与 Diff"],
  ];

  function trustBadge(trusted) {
    return el("span", {
      class: "badge " + (trusted ? "ok" : "warn"),
      text: trusted ? "允许运行 pytest / ruff" : "不允许运行 pytest / ruff",
      title: "由用户开启；开启后 Agent 的 run_pytest / run_ruff 工具可用",
    });
  }

  async function renderProject(route) {
    const project = await api.get(`/api/projects/${route.projectId}`);
    state.project = project;
    const tabs = el("div", { class: "tabs" }, TABS.map(([key, label]) =>
      el("a", { href: `#/projects/${project.id}/${key}`, class: route.tab === key ? "active" : "", text: label })
    ));
    app.append(
      el("div", { class: "row", style: "margin-bottom:12px" },
        el("h1", { style: "margin:0;font-size:20px", text: project.name }),
        trustBadge(project.trust_code_execution),
        el("span", { class: "small muted", text: project.root_path })
      ),
      tabs
    );
    if (route.tab === "files") await renderFiles(route);
    else if (route.tab === "chat") await renderChat(route);
    else if (route.tab === "agent") await renderAgent(route);
    else if (route.tab === "changes") await renderChanges(route);
    else app.append(el("p", { class: "muted", text: "未知页面" }));
  }

  // ---------- 文件 ----------

  async function renderFiles(route) {
    const tree = await api.get(`/api/projects/${route.projectId}/files/tree`);
    const contentPane = el("div", { class: "grow" }, el("p", { class: "muted", text: "选择左侧文件查看内容（只显示已索引的文件）。" }));
    const treeEl = el("div", { class: "tree" });
    function build(node, parentUl) {
      for (const child of node.children) {
        const li = el("li");
        if (child.type === "dir") {
          li.className = "dir";
          li.append(el("div", { class: "name", text: child.name + "/" }));
          const ul = el("ul");
          li.append(ul);
          build(child, ul);
        } else {
          li.className = "file";
          li.textContent = child.name;
          li.addEventListener("click", () => showFile(child.path, li));
        }
        parentUl.append(li);
      }
    }
    const rootUl = el("ul");
    build(tree, rootUl);
    treeEl.append(rootUl);
    async function showFile(path, li) {
      try {
        const file = await api.get(`/api/projects/${route.projectId}/files/content?path=${encodeURIComponent(path)}`);
        contentPane.replaceChildren(
          el("div", { class: "row", style: "margin-bottom:8px" },
            el("strong", { text: file.rel_path }),
            file.stale ? el("span", { class: "badge warn", text: "文件在索引后已修改，请重新索引" }) : null,
            el("span", { class: "small muted", text: "解析：" + file.parse_status })
          ),
          el("pre", { class: "code", text: file.content })
        );
        treeEl.querySelectorAll(".file.active").forEach((n) => n.classList.remove("active"));
        li.classList.add("active");
      } catch (error) {
        toast(describeError(error), "error");
      }
    }
    const query = route.query.get("file");
    app.append(el("div", { class: "panel" }, el("h2", { text: "文件浏览" }), el("div", { class: "row", style: "align-items:flex-start" }, el("div", { class: "grow", style: "max-width:40%" }, treeEl), contentPane)));
    if (query) {
      const target = [...treeEl.querySelectorAll(".file")].find((n) => n.textContent === query.split("/").pop());
      if (target) target.click();
    }
  }

  // ---------- 问答 ----------

  async function renderChat(route) {
    const projectId = route.projectId;
    const conversations = await api.get(`/api/projects/${projectId}/conversations`);
    const sidebar = el("div", { class: "grow", style: "max-width:32%" });
    const main = el("div", { class: "grow" });
    function listConversations() {
      const ul = el("ul", { class: "list" });
      for (const c of conversations) {
        ul.append(el("li", { class: "row" },
          el("a", { href: `#/projects/${projectId}/chat?c=${c.id}`, text: c.title }),
          el("span", { class: "small muted", text: `${c.message_count} 条` })
        ));
      }
      sidebar.replaceChildren(
        el("button", { class: "primary", onclick: newConversation, text: "新建会话" }),
        conversations.length ? ul : el("p", { class: "muted", text: "暂无会话" })
      );
    }
    async function newConversation() {
      const conversation = await api.post(`/api/projects/${projectId}/conversations`, {});
      location.hash = `#/projects/${projectId}/chat?c=${conversation.id}`;
    }
    async function openConversation(id) {
      const messages = await api.get(`/api/conversations/${id}/messages`);
      const thread = el("div", {});
      for (const m of messages) {
        const body = el("div", { class: "message " + m.role, text: m.content });
        if (m.role === "assistant") {
          body.append(el("div", { class: "citations", text: "引用：" + (m.citations.length ? m.citations.map((c) => `${c.rel_path}:${c.start_line}-${c.end_line}`).join("，") : "无") }));
        }
        thread.append(body);
      }
      const input = el("textarea", { rows: 3, placeholder: "例如：login 在哪里实现？", style: "width:100%" });
      const form = el("form", { class: "row", style: "margin-top:8px", onsubmit: ask },
        input,
        el("button", { class: "primary", type: "submit", text: "提问" })
      );
      main.replaceChildren(thread, el("hr"), form);
      form.scrollIntoView();
      async function ask(event) {
        event.preventDefault();
        const content = input.value.trim();
        if (!content) return;
        input.value = "";
        thread.append(el("div", { class: "message user", text: content }));
        const pending = el("div", { class: "message assistant muted", text: "正在检索并生成回答…" });
        thread.append(pending);
        try {
          const result = await api.post(`/api/conversations/${id}/messages`, { content });
          pending.className = "message assistant";
          pending.textContent = result.answer;
          pending.append(
            el("div", { class: "citations", text: "检索模式：" + (result.retrieval_mode === "hybrid" ? "混合" : "关键词") }),
            el("div", { class: "citations", text: "引用：" + (result.citations.length ? result.citations.map((c) => `${c.rel_path}:${c.start_line}-${c.end_line}`).join("，") : "无") })
          );
          for (const warning of result.warnings) {
            pending.append(el("div", { class: "citations", text: "提示：" + warning.message }));
          }
          const conversationsNow = await api.get(`/api/projects/${projectId}/conversations`);
          conversations.splice(0, conversations.length, ...conversationsNow);
          listConversations();
        } catch (error) {
          pending.remove();
          toast(describeError(error), "error");
        }
      }
    }
    listConversations();
    const cid = Number(route.query.get("c"));
    if (cid) await openConversation(cid);
    else main.append(el("p", { class: "muted", text: "新建或选择一个会话开始提问。" }));
    app.append(el("div", { class: "panel" }, el("h2", { text: "代码问答" }), el("div", { class: "row", style: "align-items:flex-start" }, sidebar, main)));
  }

  // ---------- 任务分析 ----------

  function stopPolling() {
    if (state.pollToken) {
      clearTimeout(state.pollToken);
      state.pollToken = null;
    }
  }

  async function renderAgent(route) {
    const projectId = route.projectId;
    const input = el("textarea", { rows: 3, placeholder: "描述研发任务或 Bug，例如：分析登录失败的原因并给出修改建议", style: "width:100%" });
    const container = el("div", {});
    const form = el("form", { class: "row", style: "margin-top:8px", onsubmit: submit },
      input,
      el("button", { class: "primary", type: "submit", text: "提交任务" })
    );
    async function submit(event) {
      event.preventDefault();
      const task = input.value.trim();
      if (!task) return;
      input.value = "";
      try {
        const run = await api.post(`/api/projects/${projectId}/agent/runs`, { task });
        location.hash = `#/projects/${projectId}/agent?run=${run.id}`;
      } catch (error) {
        toast(describeError(error), "error");
      }
    }
    const runId = Number(route.query.get("run"));
    app.append(el("div", { class: "panel" }, el("h2", { text: "任务分析" }), form), container);
    if (runId) {
      const run = await api.get(`/api/agent/runs/${runId}`);
      const changesets = await api.get(`/api/projects/${projectId}/changesets?run_id=${runId}`);
      await showRun(run, changesets, container, projectId);
    } else {
      container.append(el("p", { class: "muted", text: "提交任务后，这里会逐步显示 Agent 的执行轨迹。" }));
    }
  }

  function isTerminal(status) {
    return ["done", "failed", "timeout", "cancelled", "max_steps"].includes(status);
  }

  async function showRun(run, changesets, container, projectId) {
    const header = el("div", { class: "row" },
      el("strong", { text: `任务 #${run.id}` }),
      statusBadge(run.status),
      el("span", { class: "small muted", text: `${run.step_count} 步` })
    );
    const cancel = el("button", { class: "plain", onclick: cancelRun, text: "取消任务" });
    async function cancelRun() {
      cancel.disabled = true;
      try {
        // 以服务端返回的状态为准，继续轮询直到终止
        const updated = await api.post(`/api/agent/runs/${run.id}/cancel`);
        renderRun(updated);
      } catch (error) {
        cancel.disabled = false;
        toast(describeError(error), "error");
      }
    }
    const body = el("div", {});
    const traceList = el("ul", { class: "trace" });
    const answerBox = el("div", {});
    const errorBox = el("div", {});
    container.replaceChildren(header, body);
    body.append(traceList, answerBox, errorBox);
    header.append(cancel);
    let after = 0;
    let lastStatus = null;
    async function refresh() {
      const latest = await api.get(`/api/agent/runs/${run.id}`);
      renderRun(latest);
      const page = await api.get(`/api/agent/runs/${run.id}/steps?after=${after}`);
      for (const step of page.steps) appendStep(step);
      after = page.next_after;
      if (!isTerminal(latest.status)) {
        state.pollToken = setTimeout(refresh, 1000);
      } else {
        state.pollToken = null;
      }
    }
    function renderRun(latest) {
      header.children[1].replaceWith(statusBadge(latest.status));
      header.children[2].textContent = `${latest.step_count} 步`;
      cancel.disabled = isTerminal(latest.status);
      lastStatus = latest.status;
      if (latest.error) {
        errorBox.replaceChildren(el("div", { class: "panel", style: "border-color:var(--bad)", text: `失败原因（${latest.error.code}）：${latest.error.message}` }));
      }
      if (latest.final_answer) {
        answerBox.replaceChildren(el("h3", { text: "最终回答" }), el("div", { class: "message assistant", text: latest.final_answer }));
      }
    }
    function appendStep(step) {
      const li = el("li", { class: step.state });
      if (step.tool_name) {
        li.append(
          el("div", {}, el("strong", { text: step.tool_name }), " ", el("code", { text: JSON.stringify(step.arguments) })),
          el("div", { class: "meta", text: `${step.state} · ${step.duration_ms} ms${step.truncated ? " · 结果已截断" : ""}` })
        );
        li.append(el("details", {}, el("summary", { text: "查看结果" }), el("pre", { class: "code", text: step.result || "" })));
      } else {
        const summary = JSON.parse(step.result || "{}");
        const calls = (summary.tool_calls || []).map((c) => c.name).join(", ");
        li.append(
          el("div", {}, el("strong", { text: calls ? `模型决定调用：${calls}` : "模型回复" })),
          el("div", { class: "meta", text: `${step.state} · ${step.duration_ms} ms` })
        );
        if (summary.content) li.append(el("pre", { class: "code", text: summary.content }));
      }
      traceList.append(li);
    }
    await refresh();
    if (changesets && changesets.length) {
      for (const changeset of changesets) {
        container.append(
          el("div", { class: "panel" },
            el("h3", { text: `产生的变更集 #${changeset.id}` }),
            el("div", { class: "row" }, statusBadge(changeset.status), el("a", { href: `#/projects/${projectId}/changes?id=${changeset.id}`, text: "查看 Diff 并确认" }))
          )
        );
      }
    }
  }

  // ---------- 修改与 Diff ----------

  async function renderChanges(route) {
    const projectId = route.projectId;
    const changesets = await api.get(`/api/projects/${projectId}/changesets`);
    const git = await api.get(`/api/projects/${projectId}/git/status`);
    const listing = el("ul", { class: "list" });
    for (const changeset of changesets) {
      listing.append(el("li", { class: "row" },
        el("a", { href: `#/projects/${projectId}/changes?id=${changeset.id}`, text: `#${changeset.id} ${changeset.title}` }),
        statusBadge(changeset.status),
        el("span", { class: "small muted", text: `${changeset.files.length} 个文件 · ${changeset.created_at}` })
      ));
    }
    const manual = el("details", {},
      el("summary", { text: "手动提出修改" }),
      el("p", { class: "small muted", text: "填写路径与修改内容生成变更集；生成后仍需确认才会写入文件。" }),
      (() => {
        const path = el("input", { type: "text", placeholder: "相对路径，例如 src/app.py", style: "width:100%" });
        const plan = el("input", { type: "text", placeholder: "修改计划（为什么改、改什么）", style: "width:100%" });
        const oldText = el("textarea", { rows: 4, placeholder: "原文（必须在文件中恰好出现一次）" });
        const newText = el("textarea", { rows: 4, placeholder: "新文本" });
        const form = el("form", { class: "row", onsubmit: createManual },
          el("div", { class: "grow" }, el("label", { text: "文件路径" }), path),
          el("div", { class: "grow" }, el("label", { text: "修改计划" }), plan),
          el("div", { class: "grow" }, el("label", { text: "原文" }), oldText),
          el("div", { class: "grow" }, el("label", { text: "新文本" }), newText),
          el("button", { class: "primary", type: "submit", text: "生成变更集" })
        );
        async function createManual(event) {
          event.preventDefault();
          try {
            const changeset = await api.post(`/api/projects/${projectId}/changesets`, {
              plan: plan.value,
              changes: [{ path: path.value, edits: [{ old_text: oldText.value, new_text: newText.value }] }],
            });
            toast("变更集已生成，等待确认");
            location.hash = `#/projects/${projectId}/changes?id=${changeset.id}`;
          } catch (error) {
            toast(describeError(error), "error");
          }
        }
        return form;
      })()
    );
    const detail = el("div", {});
    app.append(
      el("div", { class: "panel" }, el("h2", { text: "修改与 Diff" }), gitSummary(git), listing, el("hr"), manual),
      detail
    );
    const id = Number(route.query.get("id"));
    if (id) {
      const changeset = await api.get(`/api/changesets/${id}`);
      renderChangeset(changeset, git, detail, projectId);
    }
  }

  function gitSummary(git) {
    if (!git.is_repo) return el("p", { class: "small muted", text: "该项目不在 Git 仓库中，应用前不会检查工作区状态。" });
    if (git.clean) return el("p", { class: "small muted", text: "工作区干净。" });
    return el("p", { class: "small", style: "color:var(--warn)", text: "工作区有未提交的改动：" + git.dirty_paths.join("、") + "。应用前需要勾选确认。" });
  }

  function diffView(diffText) {
    const container = el("div", { class: "diff" });
    for (const line of diffText.split("\n")) {
      let cls = "";
      if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("\\")) cls = "meta-line";
      else if (line.startsWith("@@")) cls = "hunk";
      else if (line.startsWith("+")) cls = "add";
      else if (line.startsWith("-")) cls = "del";
      container.append(el("div", { class: cls, text: line === "" ? " " : line }));
    }
    return container;
  }

  function fileResultList(files) {
    const box = el("div", {});
    for (const file of files) {
      box.append(el("div", { class: "file-result " + file.status, text: `${file.path}：${STATUS_LABELS[file.status] || file.status}${file.error ? "（" + file.error + "）" : ""}` }));
    }
    return box;
  }

  function renderChangeset(changeset, git, container, projectId) {
    const header = el("div", { class: "row" }, el("h2", { text: `变更集 #${changeset.id}：${changeset.title}` }), statusBadge(changeset.status));
    const plan = el("p", { class: "pre-wrap", text: changeset.plan });
    const filesBox = el("div", {});
    for (const file of changeset.files) {
      const details = el("details", { open: true },
        el("summary", { text: `${file.rel_path}（+${file.additions} / -${file.deletions}）` }),
        diffView(file.diff_text)
      );
      const before = el("details", {}, el("summary", { text: "修改前" }), el("pre", { class: "code", text: file.old_content }));
      const after = el("details", {}, el("summary", { text: "修改后" }), el("pre", { class: "code", text: file.new_content }));
      filesBox.append(details, el("div", { class: "row", style: "margin-bottom:12px" }, before, after));
    }
    const errorBox = el("div", {});
    if (changeset.error) {
      errorBox.append(
        el("div", { class: "panel", style: "border-color:var(--bad)" },
          el("strong", { text: `操作结果（${changeset.error.code}）：${changeset.error.message}` }),
          changeset.error.files ? fileResultList(changeset.error.files) : null
        )
      );
    }
    const actions = el("div", { class: "row" });
    if (changeset.status === "pending") {
      const dirty = el("input", { type: "checkbox" });
      if (git.is_repo && !git.clean) {
        actions.append(el("label", { class: "check", style: "color:var(--warn)" }, dirty, "工作区有未提交的改动，我确认这些改动与本次修改无关"));
      }
      const applyBtn = el("button", { class: "primary", text: "确认应用" });
      const rejectBtn = el("button", { class: "plain", text: "拒绝", onclick: rejectChangeset });
      actions.append(applyBtn, rejectBtn);
      twoStepButton(applyBtn, applyChangeset, `再次点击确认：修改 ${changeset.files.length} 个文件`);
      async function applyChangeset() {
        applyBtn.disabled = true;
        try {
          const result = await api.post(`/api/changesets/${changeset.id}/apply`, { confirm_token: changeset.confirm_token, confirm_dirty_worktree: dirty.checked });
          toast(`已应用：${result.files.length} 个文件`);
          location.hash = `#/projects/${projectId}/changes?id=${changeset.id}`;
          render();
        } catch (error) {
          // 以服务端记录为准刷新，而不是假定成功或失败
          applyBtn.disabled = false;
          toast(describeError(error), "error");
          const latest = await api.get(`/api/changesets/${changeset.id}`).catch(() => null);
          if (latest) location.hash = `#/projects/${projectId}/changes?id=${latest.id}` + "&r=" + Date.now();
        }
      }
      async function rejectChangeset() {
        try {
          await api.post(`/api/changesets/${changeset.id}/reject`);
          toast("已拒绝");
          location.hash = `#/projects/${projectId}/changes?id=${changeset.id}`;
          render();
        } catch (error) {
          toast(describeError(error), "error");
        }
      }
      dirty.addEventListener("change", () => {
        applyBtn.disabled = git.is_repo && !git.clean && !dirty.checked;
      });
      applyBtn.disabled = git.is_repo && !git.clean && !dirty.checked;
    }
    if (changeset.status === "applied") {
      const rollbackBtn = el("button", { class: "plain", text: "从备份恢复" });
      actions.append(rollbackBtn);
      twoStepButton(rollbackBtn, rollbackChangeset, "再次点击确认恢复（不会覆盖应用后又被修改的文件）");
      async function rollbackChangeset() {
        rollbackBtn.disabled = true;
        try {
          const result = await api.post(`/api/changesets/${changeset.id}/rollback`);
          toast(result.status === "rolled_back" ? "已全部恢复" : "部分文件已跳过，请查看逐文件结果");
        } catch (error) {
          toast(describeError(error), "error");
        }
        // 无论成功与否，重新从服务端加载列表与详情，页面状态以服务端为准
        await render();
      }
    }
    container.append(header, el("div", { class: "row small muted" }, el("span", { text: `创建于 ${changeset.created_at}` }), changeset.applied_at ? el("span", { text: `应用于 ${changeset.applied_at}` }) : null, changeset.backup_dir ? el("span", { text: `备份目录：${changeset.backup_dir}` }) : null), el("h3", { text: "修改计划" }), plan, el("h3", { text: "Diff 与 before / after" }), filesBox, errorBox, actions);
  }

  // ---------- 启动 ----------

  window.addEventListener("hashchange", render);
  loadConfig()
    .catch((error) => toast(describeError(error), "error"))
    .finally(render);
})();
