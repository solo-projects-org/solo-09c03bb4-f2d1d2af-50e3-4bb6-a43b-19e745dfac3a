/* 真实浏览器(Playwright + Chromium)核对试算工作台前端行为。
 * 用法(在已安装 playwright 的环境):
 *   BASE_URL=http://127.0.0.1:8767 NODE_PATH=<playwright 所在 node_modules> \
 *     node tests/ui/trial_ui_check.cjs
 * 脚本自身会:载入样例 -> 取数 -> 制造乱序预览验证迟到结果不覆盖 ->
 * 调参保存一张草稿 -> API 换报 L1 -> 界面再保存被 409 拒 -> 重取恢复。
 */
const { chromium } = require("playwright");

const BASE = process.env.BASE_URL || "http://127.0.0.1:8767";
const SHOT_DIR = process.env.SHOT_DIR || "/workspace/.tooling/ui/shots";
const fs = require("fs");
fs.mkdirSync(SHOT_DIR, { recursive: true });

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok, detail });
  console.log((ok ? "PASS " : "FAIL ") + name + (detail ? " — " + detail : ""));
}

async function api(path, opts = {}) {
  const res = await fetch(BASE + path, {
    headers: { "Content-Type": "application/json" }, ...opts,
  });
  const body = await res.json().catch(() => null);
  return { status: res.status, body };
}

function shiftL1(lab) {
  const shift = 1.5, n = lab.n;
  return {
    lab_code: lab.lab_code, n: lab.n,
    sum_x: lab.sum_x,
    sum_y: lab.sum_y + n * shift,
    sum_xx: lab.sum_xx,
    sum_yy: lab.sum_yy + 2 * shift * lab.sum_y + n * shift * shift,
    sum_xy: lab.sum_xy + shift * lab.sum_x,
  };
}

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
  const pageErrors = [];
  const consoleErrors = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    const text = m.text();
    // 预期内的 409 保存被拒会被浏览器记一条资源加载日志,页面已用 catch 正常处理
    if (text.includes("favicon") || text.includes("Failed to load resource")) return;
    consoleErrors.push(text);
  });
  page.on("pageerror", (e) => pageErrors.push(e.message));

  try {
    await page.goto(BASE + "/", { waitUntil: "networkidle" });
    await page.screenshot({ path: SHOT_DIR + "/00-initial.png", fullPage: true });

    // 载入样例
    await page.click("#btnLoadSamples");
    await page.waitForSelector("#checkLabs .labChk", { count: 4, timeout: 10000 });
    await page.waitForFunction(() => document.querySelectorAll("#labTable tbody tr").length === 4);
    check("样例载入后勾选表出现 4 室", true);

    // 取齐本批 -> 自动预览 -> 保存按钮放开
    await page.click("#btnFetchBatch");
    await page.waitForSelector("#batchTable tbody tr", { count: 4, timeout: 10000 });
    await page.waitForFunction(() =>
      document.getElementById("previewStatus").textContent.includes("新结果已显示"),
      { timeout: 15000 });
    await page.waitForFunction(() => document.getElementById("btnSaveDraft").disabled === false,
      { timeout: 5000 });
    const batchVersions = await page.$$eval("#batchTable tbody tr td:nth-child(2)",
      els => els.map(e => e.textContent.trim()));
    check("批次表显示各室版号 v1", JSON.stringify(batchVersions) === JSON.stringify(["v1", "v1", "v1", "v1"]),
      batchVersions.join(","));
    const ssDefault = await page.textContent("#r_ss_total");
    check("默认参数完整结果已渲染(SS_total=3.945916)", ssDefault.includes("3.945916"), ssDefault.trim());
    await page.screenshot({ path: SHOT_DIR + "/01-batch-default.png", fullPage: true });

    // ---- 乱序响应测试:把第一次预览请求挂起,让第二次参数的响应先回来 ----
    let armed = false, releaseHeld = null;
    const held = new Promise((res) => { releaseHeld = res; });
    let resolveSeen;
    const seenHeldPromise = new Promise((res) => { resolveSeen = res; });
    await page.route("**/api/trial/preview", async (route) => {
      if (armed) {
        armed = false;
        resolveSeen();           // 通知 Node 侧:挂起的请求已被拦截
        await held;              // 扣住第一个请求的派发,制造迟到响应
      }
      await route.continue();
    });
    armed = true;
    await page.fill("#p_a_old", "0.90");   // 触发预览 A(a_old=0.90),被挂起
    await Promise.race([
      seenHeldPromise,
      new Promise((_, reject) => setTimeout(
        () => reject(new Error("挂起的预览请求未被拦截")), 5000)),
    ]);
    await page.waitForTimeout(350); // 等防抖(280ms)后的请求确实发出并被路由处理
    // 保存按钮应在参数变更后立即关闭(新结果未显示)
    const saveDisabledWhileDirty = await page.$eval("#btnSaveDraft", b => b.disabled);
    check("参数变更后、新结果显示前保存被禁用", saveDisabledWhileDirty === true);

    await page.fill("#p_a_old", "1.10");   // 触发预览 B(a_old=1.10),正常先返回
    await page.waitForFunction(() =>
      document.getElementById("previewStatus").textContent.includes("新结果已显示"),
      { timeout: 10000 });
    await page.waitForFunction(() => document.getElementById("btnSaveDraft").disabled === false,
      { timeout: 5000 });
    const stateB = await page.evaluate(() => ({
      seq: work.previewSeq, renderedSig: work.rendered && work.rendered.pSig,
      paramSig: JSON.stringify([readParams().a_old, readParams().b_old, readParams().a_new, readParams().b_new]),
    }));
    check("最新渲染对应 a_old=1.10", stateB.renderedSig === stateB.paramSig,
      `seq=${stateB.seq}`);
    const ssB = await page.textContent("#r_ss_total");

    // 释放迟到的 A 响应;等待后页面结果必须仍是 B
    releaseHeld();
    await page.waitForTimeout(1200);
    const ssAfterLate = await page.textContent("#r_ss_total");
    const stateAfter = await page.evaluate(() => ({
      seq: work.previewSeq, renderedSig: work.rendered && work.rendered.pSig,
      paramSig: JSON.stringify([readParams().a_old, readParams().b_old, readParams().a_new, readParams().b_new]),
    }));
    check("迟到的旧响应没有覆盖当前结果", ssAfterLate === ssB
      && stateAfter.renderedSig === stateAfter.paramSig,
      `B=${ssB.trim()} after=${ssAfterLate.trim()}`);
    await page.unroute("**/api/trial/preview");
    await page.screenshot({ path: SHOT_DIR + "/02-race-final.png", fullPage: true });

    // ---- 调到任务书仿射参数,保存唯一一张草稿 ----
    const affine = { p_a_old: "0.92", p_b_old: "0.15", p_a_new: "1.03", p_b_new: "-0.25" };
    for (const [id, val] of Object.entries(affine)) {
      await page.fill("#" + id, val);
      await page.waitForTimeout(60);
    }
    await page.waitForFunction(() =>
      document.getElementById("previewStatus").textContent.includes("新结果已显示"),
      { timeout: 10000 });
    await page.waitForFunction(() => document.getElementById("btnSaveDraft").disabled === false,
      { timeout: 5000 });
    const expected = await api("/api/trial/preview", {
      method: "POST",
      body: JSON.stringify({
        labs: (await api("/api/trial/fetch", {
          method: "POST", body: JSON.stringify({ lab_codes: ["L1", "L2", "L3", "L4"] }),
        })).body.labs,
        params: { a_old: 0.92, b_old: 0.15, a_new: 1.03, b_new: -0.25 },
      }),
    });
    const ssAffineUi = (await page.textContent("#r_ss_total")).trim();
    check("UI 仿射结果与服务端同口径一致",
      ssAffineUi === expected.body.result.ss_total.toFixed(6),
      `ui=${ssAffineUi} api=${expected.body.result.ss_total.toFixed(6)}`);

    await page.click("#btnSaveDraft");
    await page.waitForFunction(() =>
      document.getElementById("draftInfo").textContent.includes("CHK-"),
      { timeout: 10000 });
    const draftInfo = await page.textContent("#draftInfo");
    const savedId = draftInfo.match(/CHK-[A-Z0-9]+/)[0];
    check("保存后显示草稿单号", !!savedId, savedId);
    await page.waitForFunction(() =>
      document.querySelectorAll("#sheetTable tbody button[data-id]").length === 1,
      { timeout: 5000 });
    const sheetRows = await page.$$eval("#sheetTable tbody tr", trs =>
      trs.map(tr => tr.textContent.replace(/\s+/g, " ").trim().slice(0, 80)));
    check("③区列表只有一张草稿", sheetRows.length === 1 && sheetRows[0].includes(savedId),
      sheetRows.join(" | "));
    const list1 = await api("/api/sheets");
    check("API 核查单总数=1 且为草稿",
      list1.body.sheets.length === 1 && list1.body.sheets[0].status === "draft",
      JSON.stringify(list1.body.sheets));
    const detail = await api("/api/sheets/" + savedId);
    check("已存草稿复算一致且参数为仿射",
      detail.body.recompute_matches === true
      && detail.body.params.a_old === 0.92
      && detail.body.snapshot[0].version === 1);
    await page.screenshot({ path: SHOT_DIR + "/03-saved-one-draft.png", fullPage: true });

    // 趁快照仍为最新,在③区列表直接签发这张草稿(签发流程照常)
    await page.click(`#sheetTable button[data-issue="${savedId}"]`);
    await page.waitForFunction((id) => {
      const row = [...document.querySelectorAll("#sheetTable tbody tr")].find(tr => tr.textContent.includes(id));
      return row && row.textContent.includes("已签发");
    }, savedId, { timeout: 10000 });
    const listIssued = await api("/api/sheets");
    check("③区列表签发按钮可用,草稿变已签发",
      listIssued.body.sheets.length === 1
      && listIssued.body.sheets[0].sheet_id === savedId
      && listIssued.body.sheets[0].status === "issued"
      && !!listIssued.body.sheets[0].issued_at);
    await page.screenshot({ path: SHOT_DIR + "/04-issued.png", fullPage: true });

    // ---- 另一操作员成功换报 L1(v1->v2),回到页面再次保存 ----
    const labs = (await api("/api/labs")).body.labs;
    const l1 = labs.find(l => l.lab_code === "L1");
    const rep = await api("/api/labs", { method: "POST", body: JSON.stringify(shiftL1(l1)) });
    check("后台 L1 换报成功 v1->v2", rep.body.lab.version === 2, `v=${rep.body.lab.version}`);

    await page.click("#btnSaveDraft"); // 批次仍是 v1 锁定快照
    await page.waitForFunction(() =>
      document.getElementById("workbenchMsg").textContent.includes("保存被拒"),
      { timeout: 10000 });
    const wbMsg = await page.textContent("#workbenchMsg");
    const wbClass = await page.getAttribute("#workbenchMsg", "class");
    check("界面 409 横幅指出 L1 v1→v2 并提示重取",
      wbClass.includes("err") && wbMsg.includes("L1") && wbMsg.includes("v1")
      && wbMsg.includes("v2") && wbMsg.includes("重新取数"),
      wbMsg.replace(/\n/g, " / ").slice(0, 200));
    const saveDisabledAfterReject = await page.$eval("#btnSaveDraft", b => b.disabled);
    check("被拒后保存按钮冻结(须重取)", saveDisabledAfterReject === true);
    const list2 = await api("/api/sheets");
    check("保存被拒后 API 核查单仍只有 1 张(本次不建单)",
      list2.body.sheets.length === 1 && list2.body.sheets[0].sheet_id === savedId);
    // ①区勾选表版号已刷新为 v2
    const chkVersion = await page.$$eval("#checkLabs tbody tr td:nth-child(4)",
      els => els.map(e => e.textContent.trim()));
    check("409 后①/勾选区版号刷新(L1=v2)", chkVersion[0] === "v2", chkVersion.join(","));
    await page.screenshot({ path: SHOT_DIR + "/05-save-rejected.png", fullPage: true });

    // ---- 主动重取 -> 新批次 v2 + 新结果 -> 保存闸门重新放开(不再保存) ----
    await page.click("#btnRefetchBatch");
    await page.waitForFunction(() =>
      document.getElementById("batchStatus").textContent.includes("L1 v2"),
      { timeout: 10000 });
    await page.waitForFunction(() =>
      document.getElementById("previewStatus").textContent.includes("新结果已显示"),
      { timeout: 15000 });
    await page.waitForFunction(() => document.getElementById("btnSaveDraft").disabled === false,
      { timeout: 8000 });
    const batchVersions2 = await page.$$eval("#batchTable tbody tr td:nth-child(2)",
      els => els.map(e => e.textContent.trim()));
    const warnText = await page.textContent("#workbenchMsg");
    check("重取后批次表 L1=v2 且提示变动",
      batchVersions2[0] === "v2" && warnText.includes("L1") && warnText.includes("v1 → v2"),
      batchVersions2.join(","));
    const list3 = await api("/api/sheets");
    check("重取恢复后仍只有最初一张草稿(已签发单仍在列表)", list3.body.sheets.length === 1);
    await page.screenshot({ path: SHOT_DIR + "/06-refetched-v2.png", fullPage: true });

    check("浏览器无未捕获脚本错误", pageErrors.length === 0 && consoleErrors.length === 0,
      [...pageErrors, ...consoleErrors].slice(0, 3).join(" || "));
  } catch (e) {
    check("UI 检查异常: " + e.message, false, e.stack && e.stack.split("\n")[1]);
    await page.screenshot({ path: SHOT_DIR + "/error.png", fullPage: true }).catch(() => {});
  } finally {
    await browser.close();
  }

  const failed = results.filter(r => !r.ok);
  console.log(`\nUI 检查 ${results.length - failed.length}/${results.length} 通过`);
  process.exit(failed.length ? 1 : 0);
})();
