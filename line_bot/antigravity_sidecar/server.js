"use strict";

/**
 * Luka(line_bot)用の常駐サイドカー。
 *
 * antigravity-client (https://github.com/jkfujinami/antigravity-client) は
 * TypeScript/Node製で、Pythonのline_botから直接importできない。このサイドカーが
 * AntigravityClient.launch() で一度だけスタンドアロンのLanguage Serverに接続し、
 * localhost上の簡易HTTPで POST /ask を受けてgetModelResponse()を呼ぶだけの
 * 薄いブリッジとして動く。
 *
 * getModelResponse() はCascadeセッションを使わない1発リクエストなので、
 * リクエストを直列化する必要はない(同時に何本飛んできても問題ない)。
 *
 * 起動: node server.js  (環境変数 SIDECAR_PORT でポート変更可、デフォルト8799)
 */

const http = require("http");
const { AntigravityClient } = require("antigravity-client");

const PORT = parseInt(process.env.SIDECAR_PORT || "8799", 10);

// Gemini 2.5 Flash Lite (DisplayName: "Gemini 3.5 Flash Lite", enum
// GOOGLE_GEMINI_2_5_FLASH_LITE, Provider: 4)。
// `Model` enumはパッケージのトップレベルからは再exportされていないため、
// 生成物を直接requireして値を確認した上で、数値そのものを使う
// (深いパスへの依存を減らすため。将来schemaが変わってもここだけ直せば良い)。
const DEFAULT_MODEL = 1037;

let clientPromise = null;

function getClient() {
  if (!clientPromise) {
    // launch()はデフォルトでは実IDEのプロファイル(~/.gemini)ではなく
    // os.tmpdir()配下の隔離された一時プロファイルを使う(IDEの状態を汚さない)。
    // 認証(OAuthトークン)自体はAntigravity/Antigravity IDEのどちらかの
    // state.vscdbから読み取り専用で読まれるだけなので、実IDEを開いたまま
    // 併用しても壊れない。
    clientPromise = AntigravityClient.launch({ verbose: false }).catch((err) => {
      // 次のリクエストでやり直せるようにキャッシュを捨てる
      clientPromise = null;
      throw err;
    });
  }
  return clientPromise;
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = "";
    req.on("data", (chunk) => {
      data += chunk;
    });
    req.on("end", () => resolve(data));
    req.on("error", reject);
  });
}

function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    sendJson(res, 200, { ok: true });
    return;
  }

  if (req.method !== "POST" || req.url !== "/ask") {
    sendJson(res, 404, { error: "not found" });
    return;
  }

  let prompt;
  let model;
  try {
    const raw = await readBody(req);
    const parsed = JSON.parse(raw || "{}");
    prompt = parsed.prompt;
    model = parsed.model;
  } catch (e) {
    sendJson(res, 400, { error: `invalid JSON body: ${e && e.message}` });
    return;
  }

  if (typeof prompt !== "string" || !prompt.trim()) {
    sendJson(res, 400, { error: "prompt (non-empty string) is required" });
    return;
  }

  try {
    const client = await getClient();
    const text = await client.getModelResponse(
      prompt,
      typeof model === "number" ? model : DEFAULT_MODEL
    );
    sendJson(res, 200, { text });
  } catch (err) {
    console.error("[sidecar] /ask failed:", err);
    sendJson(res, 500, { error: String((err && err.message) || err) });
  }
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`[sidecar] listening on http://127.0.0.1:${PORT}`);
  // 起動直後に一度だけ事前接続しておく(最初のBotリクエストでlaunchの
  // 待ち時間を背負わなくて済むように)。失敗してもリクエスト時に再試行される。
  getClient()
    .then(() => console.log("[sidecar] AntigravityClient ready"))
    .catch((err) => console.error("[sidecar] prewarm failed (will retry on first request):", err));
});
