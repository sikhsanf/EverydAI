package com.everydai.app;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URL;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.text.NumberFormat;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Pure-Java embedded HTTP/1.1 server running locally on 127.0.0.1 inside the Android app.
 * Serves the responsive EverydAI Web UI plus offline RAG, CSV analysis, reminders, alerts,
 * changelog, and optional Ollama API forwarding (when Ollama is reachable).
 */
public class LocalServer {
    private static final int PREFERRED_PORT = 3000;
    private static final Set<String> STOP_WORDS = new HashSet<>(Arrays.asList(
            "apa", "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "ini", "itu",
            "bagaimana", "gimana", "cara", "caranya", "saya", "aku", "kamu", "bisa",
            "ada", "ga", "gak", "tidak", "kalau", "kalo", "atau", "nya", "di", "pada",
            "berapa", "tolong", "dong", "ya", "nih", "buat", "buatkan", "cek", "lihat",
            "tentang", "saat", "jika", "bila", "juga", "aja", "saja", "is", "the", "of"
    ));

    private final File baseDir;
    private final String indexHtml;
    private final Runnable onShutdown;

    private ServerSocket serverSocket;
    private ExecutorService pool;
    private volatile boolean running = false;
    private int port = PREFERRED_PORT;

    private volatile String activeProfile = "daily_life";
    private volatile String backendMode = "auto";
    private volatile String ollamaUrl = "http://127.0.0.1:11434";
    private volatile String ollamaModel = "qwen2.5:1.5b";
    private final Set<String> dismissedAlerts = Collections.synchronizedSet(new HashSet<>());
    private final JSONArray tasks = new JSONArray();

    public LocalServer(File baseDir, String indexHtml, Runnable onShutdown) {
        this.baseDir = baseDir;
        this.indexHtml = indexHtml;
        this.onShutdown = onShutdown;
        loadConfig();
    }

    public int start() throws IOException {
        try {
            serverSocket = new ServerSocket(PREFERRED_PORT, 32, InetAddress.getByName("127.0.0.1"));
        } catch (IOException e) {
            serverSocket = new ServerSocket(0, 32, InetAddress.getByName("127.0.0.1"));
        }
        port = serverSocket.getLocalPort();
        running = true;
        pool = Executors.newCachedThreadPool();
        Thread acceptThread = new Thread(() -> {
            while (running) {
                try {
                    Socket sock = serverSocket.accept();
                    pool.submit(() -> handleClient(sock));
                } catch (IOException e) {
                    if (!running) break;
                }
            }
        }, "EverydAI-Accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
        return port;
    }

    public void stop() {
        running = false;
        if (serverSocket != null) {
            try { serverSocket.close(); } catch (IOException ignored) {}
        }
        if (pool != null) {
            pool.shutdownNow();
        }
    }

    public int getPort() {
        return port;
    }

    private void loadConfig() {
        File cfg = new File(baseDir, "models/backend_config.json");
        if (!cfg.isFile()) return;
        try {
            JSONObject obj = new JSONObject(readFile(cfg));
            String b = obj.optString("backend", "").trim();
            if (!b.isEmpty()) backendMode = b;
            String u = obj.optString("ollama_url", "").trim();
            if (!u.isEmpty()) ollamaUrl = normalizeUrl(u);
            String m = obj.optString("ollama_model", "").trim();
            if (!m.isEmpty()) ollamaModel = m;
        } catch (Exception ignored) {}
    }

    private void saveConfig() {
        File cfg = new File(baseDir, "models/backend_config.json");
        try {
            cfg.getParentFile().mkdirs();
            JSONObject obj = new JSONObject();
            obj.put("backend", backendMode);
            obj.put("ollama_url", ollamaUrl);
            obj.put("ollama_model", ollamaModel);
            writeFile(cfg, obj.toString(2));
        } catch (Exception ignored) {}
    }

    private String normalizeUrl(String raw) {
        String u = raw == null ? "http://127.0.0.1:11434" : raw.trim();
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    private void handleClient(Socket sock) {
        try {
            sock.setSoTimeout(30000);
            InputStream in = new BufferedInputStream(sock.getInputStream());
            OutputStream out = sock.getOutputStream();

            String reqLine = readLine(in);
            if (reqLine == null || reqLine.isEmpty()) return;
            String[] parts = reqLine.split(" ");
            if (parts.length < 2) return;
            String method = parts[0].trim();
            String rawTarget = parts[1].trim();

            Map<String, String> headers = new HashMap<>();
            String hLine;
            while ((hLine = readLine(in)) != null && !hLine.isEmpty()) {
                int idx = hLine.indexOf(':');
                if (idx > 0) {
                    headers.put(hLine.substring(0, idx).trim().toLowerCase(Locale.ROOT),
                            hLine.substring(idx + 1).trim());
                }
            }

            int contentLen = 0;
            String cl = headers.get("content-length");
            if (cl != null) {
                try { contentLen = Integer.parseInt(cl); } catch (NumberFormatException ignored) {}
            }
            byte[] body = new byte[0];
            if (contentLen > 0 && contentLen < 16 * 1024 * 1024) {
                body = new byte[contentLen];
                int read = 0;
                while (read < contentLen) {
                    int n = in.read(body, read, contentLen - read);
                    if (n < 0) break;
                    read += n;
                }
            }

            String path = rawTarget;
            String queryStr = "";
            int qIdx = rawTarget.indexOf('?');
            if (qIdx >= 0) {
                path = rawTarget.substring(0, qIdx);
                queryStr = rawTarget.substring(qIdx + 1);
            }
            Map<String, String> qs = parseQuery(queryStr);
            route(method, path, qs, body, out);
            out.flush();
        } catch (Exception ignored) {
        } finally {
            try { sock.close(); } catch (IOException ignored) {}
        }
    }

    private void route(String method, String path, Map<String, String> qs, byte[] body, OutputStream out) throws Exception {
        if ("GET".equals(method)) {
            if ("/".equals(path) || "/index.html".equals(path)) {
                sendBytes(out, 200, "OK", "text/html; charset=utf-8", indexHtml.getBytes(StandardCharsets.UTF_8));
                return;
            }
            if ("/favicon.ico".equals(path)) {
                sendBytes(out, 204, "No Content", "image/x-icon", new byte[0]);
                return;
            }
            if ("/api/status".equals(path)) {
                sendJson(out, 200, buildStatus());
                return;
            }
            if ("/api/update/status".equals(path)) {
                sendJson(out, 200, buildUpdateStatus(false));
                return;
            }
            if ("/api/changelog".equals(path)) {
                sendJson(out, 200, buildChangelog());
                return;
            }
            if ("/api/models".equals(path)) {
                sendJson(out, 200, buildModelsStatus());
                return;
            }
            if ("/api/alerts".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true).put("alerts", buildAlerts()));
                return;
            }
            if ("/api/tasks".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true).put("tasks", tasks));
                return;
            }
            if ("/api/reminders".equals(path)) {
                String prof = validProfile(qs.get("profile"));
                sendJson(out, 200, new JSONObject().put("ok", true).put("reminders", loadReminders(prof)));
                return;
            }
            if ("/api/files".equals(path)) {
                JSONObject res = new JSONObject();
                res.put("ok", true);
                res.put("profile", activeProfile);
                res.put("docs", listDocs(activeProfile));
                res.put("output", listOutputFiles());
                sendJson(out, 200, res);
                return;
            }
            if ("/api/map/info".equals(path)) {
                sendJson(out, 200, new JSONObject()
                        .put("available", false)
                        .put("hint", "Mode mobile: taruh file map.mbtiles di penyimpanan lokal untuk peta offline."));
                return;
            }
            if (path.startsWith("/output/")) {
                String fname = URLDecoder.decode(path.substring("/output/".length()), "UTF-8");
                fname = new File(fname).getName();
                File f = new File(baseDir, "output/" + fname);
                if (!f.isFile()) {
                    sendJson(out, 404, new JSONObject().put("ok", false).put("error", "File tidak ditemukan."));
                    return;
                }
                String ctype = fname.toLowerCase(Locale.ROOT).endsWith(".csv")
                        ? "text/csv; charset=utf-8" : "text/html; charset=utf-8";
                sendBytes(out, 200, "OK", ctype, readBytes(f));
                return;
            }
        }

        if ("POST".equals(method)) {
            JSONObject req = parseJsonObject(body);
            if ("/api/switch".equals(path)) {
                String prof = validProfile(req.optString("profile", activeProfile));
                activeProfile = prof;
                JSONObject info = buildProfiles().optJSONObject(prof);
                sendJson(out, 200, new JSONObject()
                        .put("ok", true)
                        .put("profile", prof)
                        .put("profile_info", info)
                        .put("llm", buildLlmStatus()));
                return;
            }
            if ("/api/chat".equals(path)) {
                String msg = req.optString("message", "").trim();
                boolean ragOn = req.optBoolean("rag_enabled", true);
                boolean duetBg = req.optBoolean("duet_background", false);
                if (msg.isEmpty()) {
                    sendJson(out, 400, new JSONObject().put("ok", false).put("error", "Pesan kosong."));
                    return;
                }
                if (duetBg) {
                    JSONObject task = new JSONObject();
                    task.put("id", UUID.randomUUID().toString().substring(0, 6));
                    task.put("profile", activeProfile);
                    task.put("prompt", msg);
                    task.put("status", "done");
                    JSONObject ans = handleChat(msg, ragOn, req.optJSONArray("history"));
                    task.put("answer", ans.optString("reply", ""));
                    task.put("created_at", nowStr());
                    tasks.put(task);
                    sendJson(out, 200, new JSONObject().put("ok", true).put("mode", "background").put("task", task));
                    return;
                }
                sendJson(out, 200, handleChat(msg, ragOn, req.optJSONArray("history")));
                return;
            }
            if ("/api/search".equals(path)) {
                String q = req.optString("query", "").trim();
                JSONArray hits = searchDocs(activeProfile, q, 6);
                sendJson(out, 200, new JSONObject().put("ok", true).put("results", hits));
                return;
            }
            if ("/api/export".equals(path)) {
                String fname = new File(req.optString("filename", "everydai_export.html")).getName();
                String content = req.optString("content", "");
                String fmt = req.optString("format", "html").toLowerCase(Locale.ROOT);
                if (!fname.endsWith("." + fmt)) fname = fname + "." + fmt;
                File outDir = new File(baseDir, "output");
                outDir.mkdirs();
                File target = new File(outDir, fname);
                if ("csv".equals(fmt) && !content.startsWith("\uFEFF")) content = "\uFEFF" + content;
                writeFile(target, content);
                sendJson(out, 200, new JSONObject()
                        .put("ok", true)
                        .put("filename", fname)
                        .put("url", "/output/" + URLEncoder.encode(fname, "UTF-8").replace("+", "%20")));
                return;
            }
            if ("/api/alerts/scan".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true).put("alerts", buildAlerts()));
                return;
            }
            if ("/api/alerts/dismiss".equals(path)) {
                String id = req.optString("id", "");
                if (!id.isEmpty()) dismissedAlerts.add(id);
                sendJson(out, 200, new JSONObject().put("ok", true));
                return;
            }
            if ("/api/reminders".equals(path)) {
                String prof = validProfile(req.optString("profile", activeProfile));
                String text = req.optString("text", "").trim();
                String due = req.optString("due_at", "").trim();
                JSONArray list = loadReminders(prof);
                JSONObject item = new JSONObject()
                        .put("id", UUID.randomUUID().toString().substring(0, 8))
                        .put("text", text)
                        .put("due_at", due.isEmpty() ? nowStr() : due)
                        .put("created_at", nowStr());
                list.put(item);
                saveReminders(prof, list);
                sendJson(out, 200, new JSONObject().put("ok", true).put("reminder", item));
                return;
            }
            if ("/api/backend/config".equals(path)) {
                if (req.has("backend")) backendMode = req.optString("backend", backendMode);
                if (req.has("ollama_url") && !req.optString("ollama_url").trim().isEmpty()) {
                    ollamaUrl = normalizeUrl(req.optString("ollama_url"));
                }
                if (req.has("ollama_model") && !req.optString("ollama_model").trim().isEmpty()) {
                    ollamaModel = req.optString("ollama_model").trim();
                }
                saveConfig();
                sendJson(out, 200, new JSONObject()
                        .put("ok", true)
                        .put("llm", buildLlmStatus())
                        .put("models", buildModelsStatus()));
                return;
            }
            if ("/api/update/check".equals(path)) {
                sendJson(out, 200, buildUpdateStatus(true));
                return;
            }
            if ("/api/update/install".equals(path)) {
                sendJson(out, 200, new JSONObject()
                        .put("ok", false)
                        .put("error", "Untuk versi Android APK, silakan unduh APK terbaru dari folder Google Drive / GitHub."));
                return;
            }
            if ("/api/voice/speak".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true).put("fallback", "browser"));
                return;
            }
            if ("/api/voice/transcribe".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", false).put("error", "Whisper lokal belum dibundle di APK ringan."));
                return;
            }
            if ("/api/shutdown".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true));
                if (onShutdown != null) {
                    new Thread(() -> {
                        try { Thread.sleep(250); } catch (InterruptedException ignored) {}
                        onShutdown.run();
                    }).start();
                }
                return;
            }
            if ("/api/restart".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true));
                return;
            }
        }

        if ("DELETE".equals(method) && path.startsWith("/api/reminders")) {
            String prof = validProfile(qs.get("profile"));
            String rid = qs.get("id");
            if ((rid == null || rid.isEmpty()) && path.startsWith("/api/reminders/")) {
                rid = path.substring("/api/reminders/".length());
            }
            JSONArray list = loadReminders(prof);
            JSONArray kept = new JSONArray();
            for (int i = 0; i < list.length(); i++) {
                JSONObject o = list.optJSONObject(i);
                if (o != null && !o.optString("id").equals(rid)) kept.put(o);
            }
            saveReminders(prof, kept);
            sendJson(out, 200, new JSONObject().put("ok", true));
            return;
        }

        sendJson(out, 404, new JSONObject().put("ok", false).put("error", "Endpoint tidak ditemukan: " + path));
    }

    private JSONObject handleChat(String message, boolean ragEnabled, JSONArray history) throws Exception {
        JSONObject resp = new JSONObject();
        JSONArray citations = new JSONArray();
        JSONArray toolsUsed = new JSONArray();
        String lower = message.toLowerCase(Locale.ROOT);

        // 1. Check CSV analysis triggers (exact math, works 100% offline!)
        String csvToolResult = null;
        if ("office".equals(activeProfile)) {
            if (lower.contains("kas") || lower.contains("total transaksi") || lower.contains("omzet") || lower.contains("pemasukan")) {
                csvToolResult = analyzeKasHarian();
                toolsUsed.put(new JSONObject().put("name", "analyze_csv").put("args", new JSONObject()
                        .put("filename", "kas_harian.csv").put("operation", "sum:total")));
            } else if (lower.contains("stok") || lower.contains("restock") || lower.contains("menipis") || lower.contains("po")) {
                csvToolResult = analyzeStokMenipis();
                toolsUsed.put(new JSONObject().put("name", "analyze_csv").put("args", new JSONObject()
                        .put("filename", "stok_toko.csv").put("operation", "filter:stok<=min_stok")));
            }
        } else if (lower.contains("obat")) {
            csvToolResult = readObatSummary();
            toolsUsed.put(new JSONObject().put("name", "analyze_csv").put("args", new JSONObject()
                    .put("filename", "obat_dasar.csv").put("operation", "summary")));
        }

        // 2. Local RAG search across bundled docs
        JSONArray hits = ragEnabled ? searchDocs(activeProfile, message, 3) : new JSONArray();
        StringBuilder ragCtx = new StringBuilder();
        for (int i = 0; i < hits.length(); i++) {
            JSONObject h = hits.optJSONObject(i);
            if (h == null) continue;
            citations.put(new JSONObject()
                    .put("filename", h.optString("filename"))
                    .put("section", h.optString("section")));
            ragCtx.append("\n[").append(h.optString("filename")).append(" - ").append(h.optString("section")).append("]\n");
            ragCtx.append(h.optString("content")).append("\n");
        }

        // 3. Try Ollama if reachable
        List<String> ollamaModels = fetchOllamaTags(1200);
        if (ollamaModels != null && !ollamaModels.isEmpty()) {
            String modelToUse = ollamaModels.contains(ollamaModel) ? ollamaModel : ollamaModels.get(0);
            String ollamaReply = callOllamaChat(modelToUse, message, history, ragCtx.toString(), csvToolResult);
            if (ollamaReply != null && !ollamaReply.trim().isEmpty()) {
                return resp.put("ok", true)
                        .put("reply", ollamaReply.trim())
                        .put("citations", citations)
                        .put("tools", toolsUsed)
                        .put("engine", "ollama:" + modelToUse);
            }
        }

        // 4. Built-in Offline RAG & CSV Engine (works 100% offline with zero setup!)
        StringBuilder reply = new StringBuilder();
        if (csvToolResult != null) {
            reply.append(csvToolResult).append("\n\n");
        }
        if (hits.length() > 0) {
            reply.append("**Referensi Dokumen Lokal:**\n");
            for (int i = 0; i < hits.length(); i++) {
                JSONObject h = hits.optJSONObject(i);
                if (h == null) continue;
                String snippet = h.optString("content", "").trim();
                if (snippet.length() > 650) snippet = snippet.substring(0, 650) + "...";
                reply.append("\n### ").append(h.optString("filename"))
                        .append(" — ").append(h.optString("section")).append("\n")
                        .append(snippet).append("\n");
            }
        } else if (csvToolResult == null) {
            reply.append("Mode **Offline RAG & CSV** aktif (tidak ada Ollama yang terhubung ke HP ini).\n\n")
                    .append("Coba tanya kata kunci yang ada di dokumen lokal:\n");
            if ("daily_life".equals(activeProfile)) {
                reply.append("- Luka bakar, oralit, demam, obat dasar\n")
                        .append("- MCB listrik jeglek, motor mogok, bocor\n")
                        .append("- Air bersih, blackout, gempa, darurat\n")
                        .append("- Konversi dapur, biaya listrik kWh\n");
            } else {
                reply.append("- Cek stok menipis (analisa `stok_toko.csv`)\n")
                        .append("- Rekap total kas harian (hitung `kas_harian.csv`)\n")
                        .append("- Template Invoice / Surat Jalan\n");
            }
            reply.append("\n*Tip:* Untuk chat AI generatif penuh di HP, sambungkan URL Ollama (Termux atau Wi-Fi laptop) di menu **Models & Setup**.");
        }

        return resp.put("ok", true)
                .put("reply", reply.toString().trim())
                .put("citations", citations)
                .put("tools", toolsUsed)
                .put("engine", "offline_rag");
    }

    private String callOllamaChat(String model, String userMsg, JSONArray history, String ragCtx, String csvResult) {
        try {
            URL u = new URL(ollamaUrl + "/api/chat");
            HttpURLConnection conn = (HttpURLConnection) u.openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(2500);
            conn.setReadTimeout(90000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            String sysPrompt = readFile(new File(baseDir, "profiles/" + activeProfile + "/system.txt"));
            if (!ragCtx.isEmpty()) sysPrompt += "\n\nKONTEKS LOKAL:\n" + ragCtx;
            if (csvResult != null) sysPrompt += "\n\nHASIL ANALISA CSV:\n" + csvResult;

            JSONArray msgs = new JSONArray();
            msgs.put(new JSONObject().put("role", "system").put("content", sysPrompt));
            if (history != null) {
                int start = Math.max(0, history.length() - 4);
                for (int i = start; i < history.length(); i++) {
                    JSONObject m = history.optJSONObject(i);
                    if (m != null) msgs.put(m);
                }
            }
            msgs.put(new JSONObject().put("role", "user").put("content", userMsg));

            JSONObject payload = new JSONObject()
                    .put("model", model)
                    .put("messages", msgs)
                    .put("stream", false)
                    .put("options", new JSONObject().put("num_ctx", 4096));

            try (OutputStream os = conn.getOutputStream()) {
                os.write(payload.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (conn.getResponseCode() != 200) return null;
            String raw = readStream(conn.getInputStream());
            JSONObject obj = new JSONObject(raw);
            JSONObject msgObj = obj.optJSONObject("message");
            return msgObj != null ? msgObj.optString("content", "") : null;
        } catch (Exception e) {
            return null;
        }
    }

    private List<String> fetchOllamaTags(int timeoutMs) {
        try {
            URL u = new URL(ollamaUrl + "/api/tags");
            HttpURLConnection conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            if (conn.getResponseCode() != 200) return null;
            JSONObject obj = new JSONObject(readStream(conn.getInputStream()));
            JSONArray arr = obj.optJSONArray("models");
            List<String> out = new ArrayList<>();
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject m = arr.optJSONObject(i);
                    if (m != null && !m.optString("name").isEmpty()) out.add(m.optString("name"));
                }
            }
            return out;
        } catch (Exception e) {
            return null;
        }
    }

    private String analyzeStokMenipis() {
        File f = new File(baseDir, "profiles/office/docs/stok_toko.csv");
        if (!f.isFile()) return "File `stok_toko.csv` tidak ditemukan.";
        List<String[]> rows = readCsv(f);
        if (rows.size() < 2) return "Data `stok_toko.csv` kosong.";
        String[] hdr = rows.get(0);
        int iNama = colIdx(hdr, "nama", "produk", "barang", "item");
        int iStok = colIdx(hdr, "stok", "qty");
        int iMin = colIdx(hdr, "min_stok", "minimum", "min");
        int iSat = colIdx(hdr, "satuan", "unit");
        if (iStok < 0 || iMin < 0) return "Kolom `stok` / `min_stok` tidak ditemukan di `stok_toko.csv`.";

        StringBuilder sb = new StringBuilder();
        List<String> lowItems = new ArrayList<>();
        for (int r = 1; r < rows.size(); r++) {
            String[] row = rows.get(r);
            if (row.length <= Math.max(iStok, iMin)) continue;
            double stok = parseNum(row[iStok]);
            double min = parseNum(row[iMin]);
            if (stok <= min) {
                String nama = (iNama >= 0 && iNama < row.length) ? row[iNama] : "Item #" + r;
                String sat = (iSat >= 0 && iSat < row.length) ? " " + row[iSat] : "";
                lowItems.add("- **" + nama + "**: sisa `" + fmtNum(stok) + "` / min `" + fmtNum(min) + "`" + sat);
            }
        }
        sb.append("**Hasil Analisa `stok_toko.csv` (stok <= min_stok):** ")
                .append(lowItems.size()).append(" barang perlu restock.\n\n");
        for (String line : lowItems) sb.append(line).append("\n");
        return sb.toString().trim();
    }

    private String analyzeKasHarian() {
        File f = new File(baseDir, "profiles/office/docs/kas_harian.csv");
        if (!f.isFile()) return "File `kas_harian.csv` tidak ditemukan.";
        List<String[]> rows = readCsv(f);
        if (rows.size() < 2) return "Data `kas_harian.csv` kosong.";
        String[] hdr = rows.get(0);
        int iTotal = colIdx(hdr, "total", "nominal", "jumlah", "nilai");
        if (iTotal < 0) iTotal = hdr.length - 1;
        double sum = 0;
        int count = 0;
        double max = 0;
        for (int r = 1; r < rows.size(); r++) {
            String[] row = rows.get(r);
            if (row.length <= iTotal) continue;
            double val = parseNum(row[iTotal]);
            sum += val;
            if (val > max) max = val;
            count++;
        }
        double avg = count > 0 ? sum / count : 0;
        return "**Rekap `kas_harian.csv` (" + count + " transaksi):**\n"
                + "- **Total:** Rp " + fmtRp(sum) + "\n"
                + "- **Rata-rata:** Rp " + fmtRp(avg) + "\n"
                + "- **Tertinggi:** Rp " + fmtRp(max);
    }

    private String readObatSummary() {
        File f = new File(baseDir, "profiles/daily_life/docs/obat_dasar.csv");
        if (!f.isFile()) return "File `obat_dasar.csv` tidak ditemukan.";
        List<String[]> rows = readCsv(f);
        StringBuilder sb = new StringBuilder("**Ringkasan `obat_dasar.csv`:**\n\n");
        for (int r = 1; r < rows.size(); r++) {
            sb.append("- ").append(String.join(" | ", rows.get(r))).append("\n");
        }
        return sb.toString().trim();
    }

    private JSONArray buildAlerts() {
        JSONArray out = new JSONArray();
        File f = new File(baseDir, "profiles/office/docs/stok_toko.csv");
        if (f.isFile()) {
            List<String[]> rows = readCsv(f);
            if (rows.size() > 1) {
                String[] hdr = rows.get(0);
                int iStok = colIdx(hdr, "stok", "qty");
                int iMin = colIdx(hdr, "min_stok", "minimum", "min");
                int lowCount = 0;
                for (int r = 1; r < rows.size(); r++) {
                    String[] row = rows.get(r);
                    if (iStok >= 0 && iMin >= 0 && row.length > Math.max(iStok, iMin)) {
                        if (parseNum(row[iStok]) <= parseNum(row[iMin])) lowCount++;
                    }
                }
                if (lowCount > 0 && !dismissedAlerts.contains("low_stock_toko")) {
                    try {
                        out.put(new JSONObject()
                                .put("id", "low_stock_toko")
                                .put("profile", "office")
                                .put("category", "low_stock")
                                .put("severity", "warn")
                                .put("title", lowCount + " item stok menipis (stok_toko.csv)")
                                .put("message", "Stok barang sudah menyentuh atau di bawah batas minimum.")
                                .put("action_prompt", "Cek barang stok menipis di stok_toko.csv dan buatkan draf PO restock HTML.")
                                .put("created_at", nowStr()));
                    } catch (Exception ignored) {}
                }
            }
        }
        return out;
    }

    private JSONArray searchDocs(String profile, String query, int limit) {
        File docsDir = new File(baseDir, "profiles/" + profile + "/docs");
        JSONArray results = new JSONArray();
        if (!docsDir.isDirectory()) return results;

        Set<String> tokens = tokenize(query);
        List<JSONObject> scored = new ArrayList<>();
        File[] files = docsDir.listFiles();
        if (files == null) return results;

        for (File f : files) {
            if (!f.isFile()) continue;
            String fname = f.getName();
            String content = readFile(f);
            String[] sections = content.split("(?m)(?=^#{1,3}\\s+)");
            for (String sec : sections) {
                String trimmed = sec.trim();
                if (trimmed.isEmpty()) continue;
                String secTitle = "Ringkasan";
                int nl = trimmed.indexOf('\n');
                if (trimmed.startsWith("#")) {
                    secTitle = (nl > 0 ? trimmed.substring(0, nl) : trimmed).replaceAll("^#+\\s*", "").trim();
                }
                String hay = (fname + " " + trimmed).toLowerCase(Locale.ROOT);
                int score = 0;
                for (String tok : tokens) {
                    if (hay.contains(tok)) {
                        score += secTitle.toLowerCase(Locale.ROOT).contains(tok) ? 4 : 2;
                        if (fname.toLowerCase(Locale.ROOT).contains(tok)) score += 3;
                    }
                }
                if (score > 0 || tokens.isEmpty()) {
                    try {
                        scored.add(new JSONObject()
                                .put("filename", fname)
                                .put("section", secTitle)
                                .put("content", trimmed)
                                .put("score", score));
                    } catch (Exception ignored) {}
                }
            }
        }
        scored.sort((a, b) -> Integer.compare(b.optInt("score"), a.optInt("score")));
        for (int i = 0; i < Math.min(limit, scored.size()); i++) {
            results.put(scored.get(i));
        }
        return results;
    }

    private Set<String> tokenize(String q) {
        Set<String> out = new HashSet<>();
        if (q == null) return out;
        String[] raw = q.toLowerCase(Locale.ROOT).split("[^a-z0-9]+");
        for (String t : raw) {
            if (t.length() >= 2 && !STOP_WORDS.contains(t)) out.add(t);
        }
        return out;
    }

    private JSONArray listDocs(String profile) {
        JSONArray arr = new JSONArray();
        File docsDir = new File(baseDir, "profiles/" + profile + "/docs");
        File[] files = docsDir.listFiles();
        if (files == null) return arr;
        Arrays.sort(files, Comparator.comparing(File::getName));
        for (File f : files) {
            if (!f.isFile()) continue;
            try {
                arr.put(new JSONObject()
                        .put("filename", f.getName())
                        .put("size", f.length())
                        .put("chunks", Math.max(1, (int) Math.ceil(f.length() / 500.0))));
            } catch (Exception ignored) {}
        }
        return arr;
    }

    private JSONArray listOutputFiles() {
        JSONArray arr = new JSONArray();
        File outDir = new File(baseDir, "output");
        File[] files = outDir.listFiles();
        if (files == null) return arr;
        Arrays.sort(files, (a, b) -> Long.compare(b.lastModified(), a.lastModified()));
        SimpleDateFormat fmt = new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US);
        for (File f : files) {
            if (!f.isFile() || ".gitkeep".equals(f.getName())) continue;
            try {
                arr.put(new JSONObject()
                        .put("filename", f.getName())
                        .put("size", f.length())
                        .put("mtime", fmt.format(new Date(f.lastModified())))
                        .put("url", "/output/" + URLEncoder.encode(f.getName(), "UTF-8").replace("+", "%20")));
            } catch (Exception ignored) {}
        }
        return arr;
    }

    private JSONObject buildProfiles() {
        JSONObject p = new JSONObject();
        try {
            p.put("daily_life", new JSONObject()
                    .put("key", "daily_life")
                    .put("label", "Daily Life")
                    .put("short", "Daily")
                    .put("accent", "#10b981")
                    .put("desc", "P3K & kesehatan dasar, troubleshooting rumah/kendaraan, dapur, utilitas, dan siaga darurat."));
            p.put("office", new JSONObject()
                    .put("key", "office")
                    .put("label", "Office Work")
                    .put("short", "Office")
                    .put("accent", "#f59e0b")
                    .put("desc", "Operasional toko/bisnis offline: analisa CSV stok & kas, rumus Excel, draf PO/Invoice siap-Word."));
        } catch (Exception ignored) {}
        return p;
    }

    private JSONObject buildLlmStatus() {
        JSONObject llm = new JSONObject();
        try {
            List<String> tags = fetchOllamaTags(600);
            if (tags != null && !tags.isEmpty()) {
                String model = tags.contains(ollamaModel) ? ollamaModel : tags.get(0);
                llm.put("state", "ready")
                        .put("active_backend", "ollama")
                        .put("model", model)
                        .put("detail", "Ollama terhubung (" + ollamaUrl + ")");
            } else {
                llm.put("state", "ready")
                        .put("active_backend", "llama")
                        .put("model", "Offline RAG & CSV")
                        .put("detail", "Mode offline mobile aktif (dokumen & CSV lokal siap dipakai).");
            }
        } catch (Exception ignored) {}
        return llm;
    }

    private JSONObject buildStatus() throws Exception {
        JSONArray alerts = buildAlerts();
        return new JSONObject()
                .put("ok", true)
                .put("brand", "EverydAI")
                .put("profile", activeProfile)
                .put("profiles", buildProfiles())
                .put("platform", "android-arm64")
                .put("cpu_count", Runtime.getRuntime().availableProcessors())
                .put("safe_threads", Math.max(2, Runtime.getRuntime().availableProcessors() - 2))
                .put("llm", buildLlmStatus())
                .put("voice", new JSONObject().put("stt", false).put("tts", false).put("browser_tts", true))
                .put("map", new JSONObject().put("available", false))
                .put("rag", new JSONObject().put("docs", listDocs(activeProfile)))
                .put("alert_count", alerts.length())
                .put("active_task_count", 0)
                .put("update", buildUpdateStatus(false));
    }

    private JSONObject buildModelsStatus() throws Exception {
        List<String> tags = fetchOllamaTags(600);
        boolean reachable = tags != null;
        JSONArray ollCat = new JSONArray();
        if (tags != null) {
            for (String m : tags) {
                ollCat.put(new JSONObject()
                        .put("name", m)
                        .put("label", m)
                        .put("size_gb", 0)
                        .put("installed", true)
                        .put("active", m.equals(ollamaModel))
                        .put("pull", new JSONObject().put("state", "idle")));
            }
        }
        return new JSONObject()
                .put("ok", true)
                .put("backend_mode", backendMode)
                .put("active_backend", reachable ? "ollama" : "none")
                .put("engines", new JSONObject()
                        .put("ollama", reachable)
                        .put("ollama_cli", false)
                        .put("llama", false)
                        .put("whisper", false)
                        .put("piper", false))
                .put("ollama", new JSONObject()
                        .put("reachable", reachable)
                        .put("cli_found", false)
                        .put("url", ollamaUrl)
                        .put("catalog", ollCat))
                .put("catalog", new JSONArray());
    }

    private String currentVersion() {
        File vf = new File(baseDir, "VERSION");
        if (vf.isFile()) {
            String txt = readFile(vf).trim();
            if (!txt.isEmpty()) return txt;
        }
        return "0.2.0";
    }

    private JSONObject buildUpdateStatus(boolean checkRemote) throws Exception {
        JSONObject st = new JSONObject()
                .put("ok", true)
                .put("version", currentVersion())
                .put("repo", "sikhsanf/EverydAI")
                .put("branch", "main")
                .put("installed_sha", "")
                .put("latest_sha", "")
                .put("update_available", false)
                .put("needs_restart", false)
                .put("offline", false)
                .put("last_checked_at", "");
        if (checkRemote) {
            try {
                URL u = new URL("https://api.github.com/repos/sikhsanf/EverydAI/commits/main");
                HttpURLConnection conn = (HttpURLConnection) u.openConnection();
                conn.setRequestProperty("User-Agent", "EverydAI-Android/0.2.0");
                conn.setConnectTimeout(4000);
                conn.setReadTimeout(4000);
                if (conn.getResponseCode() == 200) {
                    JSONObject head = new JSONObject(readStream(conn.getInputStream()));
                    String sha = head.optString("sha", "");
                    JSONObject c = head.optJSONObject("commit");
                    String msg = c != null ? c.optString("message", "").split("\n")[0] : "";
                    st.put("latest_sha", sha)
                            .put("latest_message", msg)
                            .put("last_checked_at", nowStr())
                            .put("update_available", false);
                } else {
                    st.put("offline", true);
                }
            } catch (Exception e) {
                st.put("offline", true).put("last_checked_at", nowStr());
            }
        }
        return st;
    }

    private JSONObject buildChangelog() throws Exception {
        File cf = new File(baseDir, "CHANGELOG.md");
        String md = cf.isFile() ? readFile(cf) : "";
        JSONArray sections = new JSONArray();
        JSONObject cur = null;
        for (String line : md.split("\n")) {
            String s = line.trim();
            if (s.startsWith("## ")) {
                if (cur != null) sections.put(cur);
                cur = new JSONObject().put("title", s.substring(3).trim()).put("items", new JSONArray());
            } else if (s.startsWith("- ") && cur != null) {
                cur.getJSONArray("items").put(s.substring(2).trim());
            }
        }
        if (cur != null) sections.put(cur);
        return new JSONObject()
                .put("ok", true)
                .put("version", currentVersion())
                .put("markdown", md)
                .put("sections", sections)
                .put("recent_commits", new JSONArray());
    }

    private JSONArray loadReminders(String profile) {
        File f = new File(baseDir, "profiles/" + profile + "/reminders.json");
        if (!f.isFile()) return new JSONArray();
        try { return new JSONArray(readFile(f)); } catch (Exception e) { return new JSONArray(); }
    }

    private void saveReminders(String profile, JSONArray arr) {
        File f = new File(baseDir, "profiles/" + profile + "/reminders.json");
        try {
            f.getParentFile().mkdirs();
            writeFile(f, arr.toString(2));
        } catch (Exception ignored) {}
    }

    private String validProfile(String p) {
        return "office".equals(p) ? "office" : "daily_life";
    }

    private List<String[]> readCsv(File f) {
        List<String[]> rows = new ArrayList<>();
        String content = readFile(f).replace("\uFEFF", "");
        for (String line : content.split("\r?\n")) {
            if (line.trim().isEmpty()) continue;
            rows.add(line.split(",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", -1));
        }
        return rows;
    }

    private int colIdx(String[] hdr, String... candidates) {
        for (int i = 0; i < hdr.length; i++) {
            String h = hdr[i].trim().toLowerCase(Locale.ROOT).replace("\"", "");
            for (String c : candidates) {
                if (h.equals(c) || h.contains(c)) return i;
            }
        }
        return -1;
    }

    private double parseNum(String raw) {
        if (raw == null) return 0;
        String s = raw.replace("\"", "").replace("Rp", "").replace("rp", "").trim();
        if (s.contains(".") && s.contains(",")) {
            if (s.lastIndexOf(',') > s.lastIndexOf('.')) {
                s = s.replace(".", "").replace(",", ".");
            } else {
                s = s.replace(",", "");
            }
        } else if (s.contains(".") && s.matches(".*\\.\\d{3}(\\.\\d{3})*$")) {
            s = s.replace(".", "");
        } else if (s.contains(",")) {
            s = s.replace(",", ".");
        }
        s = s.replaceAll("[^0-9.\\-]", "");
        try { return s.isEmpty() ? 0 : Double.parseDouble(s); } catch (NumberFormatException e) { return 0; }
    }

    private String fmtNum(double v) {
        return v == Math.rint(v) ? String.valueOf((long) v) : String.format(Locale.US, "%.2f", v);
    }

    private String fmtRp(double v) {
        NumberFormat nf = NumberFormat.getIntegerInstance(new Locale("id", "ID"));
        return nf.format(Math.round(v));
    }

    private String nowStr() {
        return new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(new Date());
    }

    private JSONObject parseJsonObject(byte[] body) {
        if (body == null || body.length == 0) return new JSONObject();
        try { return new JSONObject(new String(body, StandardCharsets.UTF_8)); } catch (Exception e) { return new JSONObject(); }
    }

    private Map<String, String> parseQuery(String qs) {
        Map<String, String> map = new HashMap<>();
        if (qs == null || qs.isEmpty()) return map;
        for (String pair : qs.split("&")) {
            int idx = pair.indexOf('=');
            try {
                if (idx >= 0) {
                    map.put(URLDecoder.decode(pair.substring(0, idx), "UTF-8"),
                            URLDecoder.decode(pair.substring(idx + 1), "UTF-8"));
                }
            } catch (Exception ignored) {}
        }
        return map;
    }

    private void sendJson(OutputStream out, int code, JSONObject obj) throws IOException {
        sendBytes(out, code, code == 200 ? "OK" : (code == 404 ? "Not Found" : "Error"),
                "application/json; charset=utf-8", obj.toString().getBytes(StandardCharsets.UTF_8));
    }

    private void sendBytes(OutputStream out, int code, String reason, String ctype, byte[] data) throws IOException {
        String hdr = "HTTP/1.1 " + code + " " + reason + "\r\n"
                + "Content-Type: " + ctype + "\r\n"
                + "Content-Length: " + data.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + "Connection: close\r\n\r\n";
        out.write(hdr.getBytes(StandardCharsets.US_ASCII));
        if (data.length > 0) out.write(data);
    }

    private String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        int b;
        while ((b = in.read()) != -1) {
            if (b == '\n') break;
            if (b != '\r') baos.write(b);
        }
        if (b == -1 && baos.size() == 0) return null;
        return baos.toString("UTF-8");
    }

    private String readFile(File f) {
        try { return new String(readBytes(f), StandardCharsets.UTF_8); } catch (IOException e) { return ""; }
    }

    private byte[] readBytes(File f) throws IOException {
        try (FileInputStream fis = new FileInputStream(f)) {
            return readAllBytes(fis);
        }
    }

    private String readStream(InputStream is) throws IOException {
        try { return new String(readAllBytes(is), StandardCharsets.UTF_8); } finally { is.close(); }
    }

    private byte[] readAllBytes(InputStream is) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = is.read(buf)) != -1) baos.write(buf, 0, n);
        return baos.toByteArray();
    }

    private void writeFile(File f, String content) throws IOException {
        try (FileOutputStream fos = new FileOutputStream(f)) {
            fos.write(content.getBytes(StandardCharsets.UTF_8));
        }
    }
}
