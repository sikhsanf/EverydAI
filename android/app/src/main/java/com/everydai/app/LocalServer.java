package com.everydai.app;

import android.app.ActivityManager;
import android.content.Context;
import android.os.Build;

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
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Pure-Java embedded HTTP/1.1 server running locally on 127.0.0.1 inside the Android app.
 * Features:
 * - Built-in native arm64-v8a llama-server launcher (libllama_server.so) on port 8081
 * - 1-click HuggingFace GGUF downloader (Qwen 2.5 1.5B / 3B) with progress, cancel, auto-start
 * - Optional Ollama forwarding (when Ollama is reachable)
 * - Zero-setup Offline RAG & CSV Engine fallback
 */
public class LocalServer {
    private static final int PREFERRED_PORT = 3000;
    private static final int LLAMA_PORT = 8081;
    private static final String DEFAULT_VERSION = "0.6.0";

    private static final Set<String> STOP_WORDS = new HashSet<>(Arrays.asList(
            "apa", "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "ini", "itu",
            "bagaimana", "gimana", "cara", "caranya", "saya", "aku", "kamu", "bisa",
            "ada", "ga", "gak", "tidak", "kalau", "kalo", "atau", "nya", "pada",
            "berapa", "tolong", "dong", "ya", "nih", "buat", "buatkan", "cek", "lihat",
            "tentang", "saat", "jika", "bila", "juga", "aja", "saja", "is", "the", "of"
    ));

    private static class ModelSpec {
        final String id;
        final String name;
        final String tag;
        final String sizeLabel;
        final String desc;
        final String filename;
        final String url;

        ModelSpec(String id, String name, String tag, String sizeLabel, String desc, String filename, String url) {
            this.id = id;
            this.name = name;
            this.tag = tag;
            this.sizeLabel = sizeLabel;
            this.desc = desc;
            this.filename = filename;
            this.url = url;
        }
    }

    private static class DownloadState {
        volatile String state = "idle"; // idle, downloading, done, error, cancelled
        volatile long downloadedBytes = 0;
        volatile long totalBytes = 0;
        volatile int percent = 0;
        volatile double speedMbps = 0;
        volatile String error = "";
        final AtomicBoolean cancelFlag = new AtomicBoolean(false);
    }

    private static final List<ModelSpec> MODEL_CATALOG = Arrays.asList(
            new ModelSpec(
                    "qwen25_0.5b",
                    "Qwen 2.5 0.5B Instruct",
                    "Ultra Ringan (HP RAM 4 GB)",
                    "~0,40 GB",
                    "Super ringan & instan (~0,8 GB aktif). Aman di HP RAM kecil atau untuk tanya cepat.",
                    "qwen2.5-0.5b-instruct-q4_k_m.gguf",
                    "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf"
            ),
            new ModelSpec(
                    "qwen25_1.5b",
                    "Qwen 2.5 1.5B Instruct",
                    "Rekomendasi HP & Offline Cepat",
                    "~1,04 GB",
                    "Cepat di CPU ARM64 + hemat RAM (~1,6 GB aktif). Cocok untuk Daily Life & Office ringan di HP.",
                    "qwen2.5-1.5b-instruct-q4_k_m.gguf",
                    "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"
            ),
            new ModelSpec(
                    "qwen25_3b",
                    "Qwen 2.5 3B Instruct",
                    "Seimbang (HP RAM 12 GB)",
                    "~1,96 GB",
                    "Penalaran & draf surat/PO/rumus Excel lebih tajam (~2,8 GB aktif). Ideal untuk HP RAM 12 GB+.",
                    "qwen2.5-3b-instruct-q4_k_m.gguf",
                    "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf"
            ),
            new ModelSpec(
                    "qwen25_7b",
                    "Qwen 2.5 7B Instruct",
                    "Pro (HP RAM 16 GB+)",
                    "~4,68 GB",
                    "Kualitas tertinggi (~5,8 GB aktif). Hanya disarankan untuk perangkat RAM 16 GB+ (lambat di CPU HP).",
                    "Qwen2.5-7B-Instruct-Q4_K_M.gguf",
                    "https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF/resolve/main/Qwen2.5-7B-Instruct-Q4_K_M.gguf"
            )
    );

    private final Context appContext;
    public interface ApkInstallCallback {
        void install(File apkFile);
    }

    private final File baseDir;
    private final File nativeLibDir;
    private final File modelsDir;
    private final String indexHtml;
    private final Runnable onShutdown;
    private final ApkInstallCallback onInstallApk;

    private volatile String latestVersion = "";
    private volatile String latestApkUrl = "";
    private volatile String latestApkName = "";
    private volatile String latestReleaseTitle = "";
    private volatile String latestReleaseBody = "";
    private volatile String latestReleaseDate = "";
    private volatile String lastCheckedAt = "";
    private volatile boolean updateAvailable = false;
    private volatile boolean updateOffline = false;

    private ServerSocket serverSocket;
    private ExecutorService pool;
    private volatile boolean running = false;
    private int port = PREFERRED_PORT;

    private volatile String activeProfile = "daily_life";
    private volatile String backendMode = "auto";
    private volatile String ollamaUrl = "http://127.0.0.1:11434";
    private volatile String ollamaModel = "qwen2.5:1.5b";
    private volatile String activeModelFile = "";
    private volatile String llamaState = "stopped"; // stopped, starting, ready, error
    private volatile String llamaDetail = "";
    private Process llamaProcess;
    private final Object llamaLock = new Object();

    private final ConcurrentHashMap<String, DownloadState> dlStates = new ConcurrentHashMap<>();
    private final Set<String> dismissedAlerts = Collections.synchronizedSet(new HashSet<>());
    private final JSONArray tasks = new JSONArray();

    public LocalServer(Context appContext, File baseDir, File nativeLibDir, String indexHtml, Runnable onShutdown, ApkInstallCallback onInstallApk) {
        this.appContext = appContext;
        this.baseDir = baseDir;
        this.nativeLibDir = nativeLibDir;
        this.modelsDir = new File(baseDir, "models");
        this.modelsDir.mkdirs();
        this.indexHtml = indexHtml;
        this.onShutdown = onShutdown;
        this.onInstallApk = onInstallApk;
        loadConfig();
        autoStartExistingModel();
    }

    private File llamaBinary() {
        return new File(nativeLibDir, "libllama_server.so");
    }

    private boolean hasLlamaBinary() {
        File bin = llamaBinary();
        return bin.isFile() && bin.canExecute();
    }

    private List<File> listInstalledGgufs() {
        List<File> out = new ArrayList<>();
        File[] files = modelsDir.listFiles();
        if (files == null) return out;
        for (File f : files) {
            if (f.isFile() && f.getName().toLowerCase(Locale.ROOT).endsWith(".gguf") && f.length() > 10 * 1024 * 1024) {
                out.add(f);
            }
        }
        out.sort(Comparator.comparing(File::getName));
        return out;
    }

    private void autoStartExistingModel() {
        if (!hasLlamaBinary()) return;
        File chosen = null;
        if (!activeModelFile.isEmpty()) {
            File cand = new File(modelsDir, activeModelFile);
            if (cand.isFile() && cand.length() > 10 * 1024 * 1024) chosen = cand;
        }
        if (chosen == null) {
            List<File> installed = listInstalledGgufs();
            if (!installed.isEmpty()) chosen = installed.get(0);
        }
        if (chosen != null) {
            final File toStart = chosen;
            activeModelFile = toStart.getName();
            new Thread(() -> startLlamaServer(toStart), "KitaPelita-LlamaBoot").start();
        }
    }

    private void startLlamaServer(File modelFile) {
        synchronized (llamaLock) {
            stopLlamaServerLocked();
            File bin = llamaBinary();
            if (!bin.isFile()) {
                llamaState = "error";
                llamaDetail = "Binary libllama_server.so tidak ditemukan.";
                return;
            }
            if (!modelFile.isFile()) {
                llamaState = "error";
                llamaDetail = "File model tidak ditemukan: " + modelFile.getName();
                return;
            }
            int threads = Math.max(2, Math.min(6, Runtime.getRuntime().availableProcessors() - 2));
            llamaState = "starting";
            llamaDetail = "Memuat " + modelFile.getName() + " (" + threads + " threads)...";
            try {
                ProcessBuilder pb = new ProcessBuilder(
                        bin.getAbsolutePath(),
                        "-m", modelFile.getAbsolutePath(),
                        "--host", "127.0.0.1",
                        "--port", String.valueOf(LLAMA_PORT),
                        "-c", "2048",
                        "-t", String.valueOf(threads),
                        "-np", "1"
                );
                pb.directory(baseDir);
                Map<String, String> env = pb.environment();
                env.put("LD_LIBRARY_PATH", nativeLibDir.getAbsolutePath());
                pb.redirectErrorStream(true);
                llamaProcess = pb.start();
                activeModelFile = modelFile.getName();
                saveConfig();

                // Drain stdout so subprocess never blocks on pipe buffer
                final Process p = llamaProcess;
                Thread drain = new Thread(() -> {
                    try (InputStream is = p.getInputStream()) {
                        byte[] buf = new byte[4096];
                        while (is.read(buf) != -1) {
                            // discard
                        }
                    } catch (IOException ignored) {}
                }, "KitaPelita-LlamaLog");
                drain.setDaemon(true);
                drain.start();
            } catch (Exception e) {
                llamaState = "error";
                llamaDetail = "Gagal menjalankan llama-server: " + e.getMessage();
                return;
            }
        }

        // Poll health endpoint up to 90s
        long deadline = System.currentTimeMillis() + 90_000L;
        while (System.currentTimeMillis() < deadline && running) {
            if (isLlamaHealthy(800)) {
                llamaState = "ready";
                llamaDetail = "Model lokal aktif (100% offline di HP)";
                return;
            }
            synchronized (llamaLock) {
                if (llamaProcess == null || !llamaProcess.isAlive()) {
                    llamaState = "error";
                    llamaDetail = "llama-server berhenti saat memuat model (cek RAM tersedia).";
                    return;
                }
            }
            try { Thread.sleep(600); } catch (InterruptedException ignored) { break; }
        }
        if (isLlamaHealthy(800)) {
            llamaState = "ready";
            llamaDetail = "Model lokal aktif (100% offline di HP)";
        } else if ("starting".equals(llamaState)) {
            llamaState = "error";
            llamaDetail = "Timeout memuat model ke RAM.";
        }
    }

    private void stopLlamaServerLocked() {
        if (llamaProcess != null) {
            try { llamaProcess.destroy(); } catch (Exception ignored) {}
            try { Thread.sleep(200); } catch (InterruptedException ignored) {}
            try { if (llamaProcess.isAlive()) llamaProcess.destroyForcibly(); } catch (Exception ignored) {}
            llamaProcess = null;
        }
        if (!"stopped".equals(llamaState)) llamaState = "stopped";
    }

    private boolean isLlamaHealthy(int timeoutMs) {
        try {
            URL u = new URL("http://127.0.0.1:" + LLAMA_PORT + "/health");
            HttpURLConnection conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            int code = conn.getResponseCode();
            conn.disconnect();
            return code == 200;
        } catch (Exception e) {
            return false;
        }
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
        }, "KitaPelita-Accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
        return port;
    }

    public void stop() {
        running = false;
        synchronized (llamaLock) {
            stopLlamaServerLocked();
        }
        for (DownloadState ds : dlStates.values()) ds.cancelFlag.set(true);
        if (serverSocket != null) {
            try { serverSocket.close(); } catch (IOException ignored) {}
        }
        if (pool != null) {
            pool.shutdownNow();
        }
    }

    private void loadConfig() {
        File cfg = new File(modelsDir, "backend_config.json");
        if (!cfg.isFile()) return;
        try {
            JSONObject obj = new JSONObject(readFile(cfg));
            String b = obj.optString("backend", "").trim();
            if (!b.isEmpty()) backendMode = b;
            String u = obj.optString("ollama_url", "").trim();
            if (!u.isEmpty()) ollamaUrl = normalizeUrl(u);
            String m = obj.optString("ollama_model", "").trim();
            if (!m.isEmpty()) ollamaModel = m;
            String am = obj.optString("active_model_file", "").trim();
            if (!am.isEmpty()) activeModelFile = am;
        } catch (Exception ignored) {}
    }

    private void saveConfig() {
        File cfg = new File(modelsDir, "backend_config.json");
        try {
            modelsDir.mkdirs();
            JSONObject obj = new JSONObject();
            obj.put("backend", backendMode);
            obj.put("ollama_url", ollamaUrl);
            obj.put("ollama_model", ollamaModel);
            obj.put("active_model_file", activeModelFile);
            writeFile(cfg, obj.toString(2));
        } catch (Exception ignored) {}
    }

    private String normalizeUrl(String raw) {
        String u = raw == null ? "http://127.0.0.1:11434" : raw.trim();
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    private ModelSpec findSpecById(String id) {
        for (ModelSpec s : MODEL_CATALOG) {
            if (s.id.equals(id)) return s;
        }
        return null;
    }

    private JSONObject startModelDownload(String modelId) throws Exception {
        ModelSpec spec = findSpecById(modelId);
        if (spec == null) {
            return new JSONObject().put("ok", false).put("error", "Model tidak dikenal: " + modelId);
        }
        DownloadState cur = dlStates.computeIfAbsent(modelId, k -> new DownloadState());
        if ("downloading".equals(cur.state)) {
            return new JSONObject().put("ok", true).put("id", modelId).put("state", "downloading");
        }
        cur.cancelFlag.set(false);
        cur.state = "downloading";
        cur.error = "";
        cur.downloadedBytes = 0;
        cur.totalBytes = 0;
        cur.percent = 0;
        cur.speedMbps = 0;

        Thread t = new Thread(() -> downloadWorker(spec, cur), "KitaPelita-DL-" + modelId);
        t.setDaemon(true);
        t.start();
        return new JSONObject().put("ok", true).put("id", modelId).put("state", "downloading");
    }

    private void downloadWorker(ModelSpec spec, DownloadState ds) {
        File target = new File(modelsDir, spec.filename);
        File part = new File(modelsDir, spec.filename + ".part");
        HttpURLConnection conn = null;
        try {
            modelsDir.mkdirs();
            long resumeFrom = part.isFile() ? part.length() : 0;

            String currentUrl = spec.url;
            int redirects = 0;
            while (true) {
                conn = (HttpURLConnection) new URL(currentUrl).openConnection();
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(15000);
                conn.setReadTimeout(30000);
                conn.setRequestProperty("User-Agent", "KitaPelita-Android/0.4.0");
                if (resumeFrom > 0 && redirects == 0) {
                    conn.setRequestProperty("Range", "bytes=" + resumeFrom + "-");
                }
                int code = conn.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    String loc = conn.getHeaderField("Location");
                    conn.disconnect();
                    if (loc == null || loc.isEmpty() || redirects++ >= 8) {
                        throw new IOException("Terlalu banyak redirect saat mengunduh model.");
                    }
                    if (loc.startsWith("/")) {
                        URL base = new URL(currentUrl);
                        currentUrl = base.getProtocol() + "://" + base.getHost() + loc;
                    } else {
                        currentUrl = loc;
                    }
                    continue;
                }
                if (code == 200) {
                    resumeFrom = 0;
                    long len = conn.getContentLengthLong();
                    ds.totalBytes = len > 0 ? len : 0;
                } else if (code == 206) {
                    long len = conn.getContentLengthLong();
                    ds.totalBytes = len > 0 ? resumeFrom + len : 0;
                } else {
                    throw new IOException("HTTP " + code + " dari server model.");
                }
                break;
            }

            ds.downloadedBytes = resumeFrom;
            long startedAt = System.currentTimeMillis();
            long sessionBytes = 0;

            try (InputStream is = new BufferedInputStream(conn.getInputStream());
                 FileOutputStream fos = new FileOutputStream(part, resumeFrom > 0)) {
                byte[] buf = new byte[64 * 1024];
                int n;
                long lastTick = System.currentTimeMillis();
                while ((n = is.read(buf)) != -1) {
                    if (ds.cancelFlag.get() || !running) {
                        ds.state = "cancelled";
                        return;
                    }
                    fos.write(buf, 0, n);
                    resumeFrom += n;
                    sessionBytes += n;
                    ds.downloadedBytes = resumeFrom;
                    long now = System.currentTimeMillis();
                    if (now - lastTick >= 200) {
                        double elapsedSec = Math.max(0.1, (now - startedAt) / 1000.0);
                        ds.speedMbps = Math.round(((sessionBytes / (1024.0 * 1024.0)) / elapsedSec) * 10.0) / 10.0;
                        if (ds.totalBytes > 0) {
                            ds.percent = (int) Math.min(99, (resumeFrom * 100L) / ds.totalBytes);
                        }
                        lastTick = now;
                    }
                }
            }

            if (target.exists()) target.delete();
            if (!part.renameTo(target)) {
                throw new IOException("Gagal memindahkan file model hasil unduhan.");
            }
            ds.percent = 100;
            ds.state = "done";
            activeModelFile = spec.filename;
            backendMode = "llama";
            saveConfig();
            startLlamaServer(target);
        } catch (Exception e) {
            if (ds.cancelFlag.get()) {
                ds.state = "cancelled";
            } else {
                ds.state = "error";
                ds.error = e.getMessage() != null ? e.getMessage() : e.toString();
            }
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void handleClient(Socket sock) {
        try {
            sock.setSoTimeout(120000);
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
            if ("/api/device".equals(path)) {
                sendJson(out, 200, buildDeviceCheck());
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
            if ("/api/memory".equals(path)) {
                sendJson(out, 200, getMemoryState());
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
            if ("/api/models/download".equals(path)) {
                String id = req.optString("id", "").trim();
                sendJson(out, 200, startModelDownload(id));
                return;
            }
            if ("/api/models/cancel".equals(path)) {
                String id = req.optString("id", "").trim();
                DownloadState ds = dlStates.get(id);
                if (ds != null) ds.cancelFlag.set(true);
                sendJson(out, 200, new JSONObject().put("ok", true));
                return;
            }
            if ("/api/models/select".equals(path)) {
                String fname = new File(req.optString("filename", "")).getName();
                File target = new File(modelsDir, fname);
                if (!target.isFile()) {
                    sendJson(out, 404, new JSONObject().put("ok", false).put("error", "Model belum terpasang: " + fname));
                    return;
                }
                activeModelFile = fname;
                backendMode = "llama";
                saveConfig();
                new Thread(() -> startLlamaServer(target), "KitaPelita-LlamaSwitch").start();
                sendJson(out, 200, new JSONObject().put("ok", true).put("active_model", fname).put("llm", buildLlmStatus()));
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
            if ("/api/memory/brief".equals(path)) {
                String brief = req.has("brief") ? req.optString("brief", "") : null;
                Boolean enabled = req.has("enabled") ? Boolean.valueOf(req.optBoolean("enabled", true)) : null;
                sendJson(out, 200, setMemoryBrief(brief, enabled));
                return;
            }
            if ("/api/memory/item".equals(path)) {
                JSONObject res = addMemoryItem(req.optString("text", ""), req.optString("category", "profil"));
                sendJson(out, res.optBoolean("ok", false) ? 200 : 400, res);
                return;
            }
            if ("/api/memory/delete".equals(path)) {
                boolean clearAll = req.optBoolean("clear_all", false);
                String id = req.optString("id", "").trim();
                sendJson(out, 200, deleteMemoryItem(id, clearAll));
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
                if ("llama".equals(backendMode)) autoStartExistingModel();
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
                sendJson(out, 200, downloadAndInstallApkUpdate());
                return;
            }
            if ("/api/voice/speak".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", true).put("fallback", "browser"));
                return;
            }
            if ("/api/voice/transcribe".equals(path)) {
                sendJson(out, 200, new JSONObject().put("ok", false).put("error", "Whisper lokal belum dibundle di APK ini."));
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

        // 3. Priority 1: Built-in llama-server (arm64-v8a, 100% offline on phone!)
        if (!"ollama".equals(backendMode) && "ready".equals(llamaState) && isLlamaHealthy(500)) {
            String llamaReply = callLlamaChat(message, history, ragCtx.toString(), csvToolResult);
            if (llamaReply != null && !llamaReply.trim().isEmpty()) {
                return resp.put("ok", true)
                        .put("reply", llamaReply.trim())
                        .put("citations", citations)
                        .put("tools", toolsUsed)
                        .put("engine", "llama:" + activeModelFile);
            }
        }

        // 4. Priority 2: Reachable Ollama server (Termux / LAN laptop)
        if (!"llama".equals(backendMode)) {
            List<String> ollamaModels = fetchOllamaTags(900);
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
        }

        // 5. Priority 3: Built-in Offline RAG & CSV Engine (instant before model download!)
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
            reply.append("Mode **Offline RAG & CSV** aktif. Untuk jawaban AI generatif penuh langsung di HP, klik **Unduh Sekarang** pada banner di halaman awal atau buka menu **Models & Setup** untuk mengunduh **Qwen 2.5 1.5B (~1,04 GB)**.");
        }

        return resp.put("ok", true)
                .put("reply", reply.toString().trim())
                .put("citations", citations)
                .put("tools", toolsUsed)
                .put("engine", "offline_rag");
    }

    private String callLlamaChat(String userMsg, JSONArray history, String ragCtx, String csvResult) {
        try {
            URL u = new URL("http://127.0.0.1:" + LLAMA_PORT + "/v1/chat/completions");
            HttpURLConnection conn = (HttpURLConnection) u.openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(3000);
            conn.setReadTimeout(120000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            String sysPrompt = readFile(new File(baseDir, "profiles/" + activeProfile + "/system.txt"));
            String memBlock = buildMemoryPromptBlock();
            if (!memBlock.isEmpty()) sysPrompt += "\n\n" + memBlock;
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
                    .put("messages", msgs)
                    .put("temperature", 0.35)
                    .put("max_tokens", 512)
                    .put("stream", false);

            try (OutputStream os = conn.getOutputStream()) {
                os.write(payload.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (conn.getResponseCode() != 200) return null;
            JSONObject obj = new JSONObject(readStream(conn.getInputStream()));
            JSONArray choices = obj.optJSONArray("choices");
            if (choices == null || choices.length() == 0) return null;
            JSONObject msgObj = choices.optJSONObject(0).optJSONObject("message");
            return msgObj != null ? msgObj.optString("content", "") : null;
        } catch (Exception e) {
            return null;
        }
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
            String memBlock = buildMemoryPromptBlock();
            if (!memBlock.isEmpty()) sysPrompt += "\n\n" + memBlock;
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
            JSONObject obj = new JSONObject(readStream(conn.getInputStream()));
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
            if ("ready".equals(llamaState) && !activeModelFile.isEmpty()) {
                llm.put("state", "ready")
                        .put("active_backend", "llama")
                        .put("model", activeModelFile)
                        .put("detail", llamaDetail);
                return llm;
            }
            if ("starting".equals(llamaState)) {
                llm.put("state", "starting")
                        .put("active_backend", "llama")
                        .put("model", activeModelFile)
                        .put("detail", llamaDetail);
                return llm;
            }
            if (!"llama".equals(backendMode)) {
                List<String> tags = fetchOllamaTags(500);
                if (tags != null && !tags.isEmpty()) {
                    String model = tags.contains(ollamaModel) ? ollamaModel : tags.get(0);
                    llm.put("state", "ready")
                            .put("active_backend", "ollama")
                            .put("model", model)
                            .put("detail", "Ollama terhubung (" + ollamaUrl + ")");
                    return llm;
                }
            }
            if (hasLlamaBinary() && listInstalledGgufs().isEmpty()) {
                llm.put("state", "missing_model")
                        .put("active_backend", "llama")
                        .put("model", "")
                        .put("detail", "Mesin llama.cpp ARM64 siap! Unduh Qwen 2.5 1.5B (~1,04 GB) sekali saja untuk AI 100% offline.");
                return llm;
            }
            llm.put("state", "ready")
                    .put("active_backend", "llama")
                    .put("model", "Offline RAG & CSV")
                    .put("detail", llamaDetail.isEmpty() ? "Mode offline dokumen & CSV siap." : llamaDetail);
        } catch (Exception ignored) {}
        return llm;
    }

    private double round1(double v) {
        return Math.round(v * 10.0) / 10.0;
    }

    private JSONObject buildDeviceCheck() throws Exception {
        double ramTotal = 6.0;
        double ramAvail = 3.0;
        try {
            ActivityManager am = (ActivityManager) appContext.getSystemService(Context.ACTIVITY_SERVICE);
            if (am != null) {
                ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
                am.getMemoryInfo(mi);
                if (mi.totalMem > 0) {
                    ramTotal = round1(mi.totalMem / (1024.0 * 1024.0 * 1024.0));
                    ramAvail = round1(mi.availMem / (1024.0 * 1024.0 * 1024.0));
                }
            }
        } catch (Exception ignored) {}

        double storageFree = round1(baseDir.getUsableSpace() / (1024.0 * 1024.0 * 1024.0));
        int cpuCores = Runtime.getRuntime().availableProcessors();
        String arch = (Build.SUPPORTED_ABIS != null && Build.SUPPORTED_ABIS.length > 0)
                ? Build.SUPPORTED_ABIS[0] : "arm64-v8a";
        String mfg = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER.trim();
        String mod = Build.MODEL == null ? "Android" : Build.MODEL.trim();
        String deviceName = (!mfg.isEmpty() && !mod.toLowerCase(Locale.ROOT).startsWith(mfg.toLowerCase(Locale.ROOT)))
                ? (mfg.substring(0, 1).toUpperCase(Locale.ROOT) + mfg.substring(1) + " " + mod)
                : mod;

        String[] ids = {"qwen25_0.5b", "qwen25_1.5b", "qwen25_3b", "qwen25_7b"};
        String[] olls = {"qwen2.5:0.5b", "qwen2.5:1.5b", "qwen2.5:3b", "qwen2.5:7b"};
        String[] names = {"Qwen 2.5 0.5B Instruct", "Qwen 2.5 1.5B Instruct", "Qwen 2.5 3B Instruct", "Qwen 2.5 7B Instruct"};
        String[] sizes = {"~0,40 GB", "~1,04 GB", "~1,96 GB", "~4,68 GB"};
        double[] diskGbs = {0.45, 1.15, 2.1, 4.9};
        double[] ramNeeds = {0.8, 1.6, 2.8, 5.8};

        String tier;
        String tierLabel;
        int recIdx;
        String[] statuses;
        String[] reasons;
        if (ramTotal < 5.0) {
            tier = "ultra_light";
            tierLabel = "Ultra Ringan (HP RAM Kecil)";
            recIdx = 0;
            statuses = new String[]{"recommended", "heavy", "unsupported", "unsupported"};
            reasons = new String[]{
                    "Paling pas & stabil di HP RAM < 5 GB.",
                    "Rawan force-close saat RAM penuh.",
                    "Terlalu besar untuk RAM HP ini.",
                    "Tidak didukung di RAM HP ini."
            };
        } else if (ramTotal < 10.5) {
            tier = "light";
            tierLabel = "Ringan & Cepat (HP Menengah)";
            recIdx = 1;
            statuses = new String[]{"compatible", "recommended", "heavy", "unsupported"};
            reasons = new String[]{
                    "Sangat ringan & responsif.",
                    "Keseimbangan terbaik kecepatan vs kualitas.",
                    "Butuh RAM lega; bisa agak lambat/hangat.",
                    "Terlalu berat untuk HP RAM < 11 GB."
            };
        } else if (ramTotal < 15.0) {
            tier = "balanced";
            tierLabel = "Seimbang (HP RAM 12 GB)";
            recIdx = 2;
            statuses = new String[]{"compatible", "compatible", "recommended", "heavy"};
            reasons = new String[]{
                    "Sangat ringan.",
                    "Sangat cepat untuk chat harian.",
                    "Ideal untuk jawaban lebih cerdas & dokumen.",
                    "Bisa berat & boros baterai di CPU HP."
            };
        } else {
            tier = "pro";
            tierLabel = "Flagship (HP RAM 16 GB+)";
            recIdx = 2;
            statuses = new String[]{"compatible", "compatible", "recommended", "compatible"};
            reasons = new String[]{
                    "Sangat ringan.",
                    "Sangat cepat.",
                    "Paling pas & tetap responsif di HP.",
                    "RAM cukup, tapi lambat di CPU HP."
            };
        }

        JSONArray modelsArr = new JSONArray();
        for (int i = 0; i < ids.length; i++) {
            modelsArr.put(new JSONObject()
                    .put("id", ids[i])
                    .put("ollama", olls[i])
                    .put("name", names[i])
                    .put("size_label", sizes[i])
                    .put("ram_need_gb", ramNeeds[i])
                    .put("status", statuses[i])
                    .put("reason", reasons[i]));
        }

        String storageWarning = "";
        if (storageFree > 0 && storageFree < diskGbs[recIdx] + 0.5) {
            storageWarning = "Storage bebas tinggal " + storageFree + " GB (butuh ~" + diskGbs[recIdx]
                    + " GB + margin 0,5 GB). Kosongkan storage atau pilih model lebih kecil.";
        }
        String summary = "Dengan RAM " + ramTotal + " GB (" + ramAvail + " GB bebas) & " + cpuCores
                + " core CPU (" + arch + "), rekomendasi terbaik adalah "
                + names[recIdx] + " (" + sizes[recIdx] + ").";

        return new JSONObject()
                .put("ok", true)
                .put("device_name", deviceName)
                .put("os_label", "Android " + Build.VERSION.RELEASE)
                .put("arch", arch)
                .put("is_mobile", true)
                .put("cpu_cores", cpuCores)
                .put("cpu_name", arch)
                .put("ram_total_gb", ramTotal)
                .put("ram_avail_gb", ramAvail)
                .put("storage_free_gb", storageFree)
                .put("gpu_name", "ARM64 Mobile CPU")
                .put("gpu_vram_gb", 0.0)
                .put("tier", tier)
                .put("tier_label", tierLabel)
                .put("recommended_gguf_id", ids[recIdx])
                .put("recommended_ollama", olls[recIdx])
                .put("recommended_name", names[recIdx])
                .put("recommended_size_label", sizes[recIdx])
                .put("summary", summary)
                .put("storage_warning", storageWarning)
                .put("models", modelsArr);
    }

    private JSONObject buildStatus() throws Exception {
        JSONArray alerts = buildAlerts();
        return new JSONObject()
                .put("ok", true)
                .put("brand", "KitaPelita")
                .put("profile", activeProfile)
                .put("profiles", buildProfiles())
                .put("platform", "android-arm64")
                .put("cpu_count", Runtime.getRuntime().availableProcessors())
                .put("safe_threads", Math.max(2, Math.min(6, Runtime.getRuntime().availableProcessors() - 2)))
                .put("device", buildDeviceCheck())
                .put("llm", buildLlmStatus())
                .put("voice", new JSONObject().put("stt", false).put("tts", false).put("browser_tts", true))
                .put("map", new JSONObject().put("available", false))
                .put("rag", new JSONObject().put("docs", listDocs(activeProfile)))
                .put("alert_count", alerts.length())
                .put("active_task_count", 0)
                .put("memory", getMemorySummary())
                .put("update", buildUpdateStatus(false));
    }

    private JSONObject buildModelsStatus() throws Exception {
        List<String> tags = fetchOllamaTags(500);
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

        JSONArray ggufCat = new JSONArray();
        for (ModelSpec spec : MODEL_CATALOG) {
            File f = new File(modelsDir, spec.filename);
            boolean installed = f.isFile() && f.length() > 10 * 1024 * 1024;
            DownloadState ds = dlStates.get(spec.id);
            JSONObject dlObj = new JSONObject()
                    .put("state", ds != null ? ds.state : "idle")
                    .put("downloaded_bytes", ds != null ? ds.downloadedBytes : 0)
                    .put("total_bytes", ds != null ? ds.totalBytes : 0)
                    .put("percent", ds != null ? ds.percent : 0)
                    .put("speed_mbps", ds != null ? ds.speedMbps : 0)
                    .put("error", ds != null ? ds.error : "");
            ggufCat.put(new JSONObject()
                    .put("id", spec.id)
                    .put("kind", "llm")
                    .put("name", spec.name)
                    .put("tag", spec.tag)
                    .put("size_label", spec.sizeLabel)
                    .put("desc", spec.desc)
                    .put("filename", spec.filename)
                    .put("installed", installed)
                    .put("installed_mb", installed ? Math.round(f.length() / (1024.0 * 1024.0)) : 0)
                    .put("active", installed && spec.filename.equals(activeModelFile) && "ready".equals(llamaState))
                    .put("download", dlObj));
        }

        return new JSONObject()
                .put("ok", true)
                .put("backend_mode", backendMode)
                .put("active_backend", "ready".equals(llamaState) ? "llama" : (reachable ? "ollama" : "llama"))
                .put("device", buildDeviceCheck())
                .put("engines", new JSONObject()
                        .put("ollama", reachable)
                        .put("ollama_cli", false)
                        .put("llama", hasLlamaBinary())
                        .put("whisper", false)
                        .put("piper", false))
                .put("ollama", new JSONObject()
                        .put("reachable", reachable)
                        .put("cli_found", false)
                        .put("url", ollamaUrl)
                        .put("catalog", ollCat))
                .put("catalog", ggufCat);
    }

    private String currentVersion() {
        File vf = new File(baseDir, "VERSION");
        if (vf.isFile()) {
            String txt = readFile(vf).trim();
            if (!txt.isEmpty()) return txt;
        }
        return DEFAULT_VERSION;
    }

    private int compareSemver(String a, String b) {
        String[] pa = (a == null ? "0.0.0" : a.replaceAll("^[vV]", "").trim()).split("[^0-9]+");
        String[] pb = (b == null ? "0.0.0" : b.replaceAll("^[vV]", "").trim()).split("[^0-9]+");
        int n = Math.max(pa.length, pb.length);
        for (int i = 0; i < n; i++) {
            int va = 0;
            int vb = 0;
            try { if (i < pa.length && !pa[i].isEmpty()) va = Integer.parseInt(pa[i]); } catch (NumberFormatException ignored) {}
            try { if (i < pb.length && !pb[i].isEmpty()) vb = Integer.parseInt(pb[i]); } catch (NumberFormatException ignored) {}
            if (va != vb) return Integer.compare(va, vb);
        }
        return 0;
    }

    private JSONObject buildUpdateStatus(boolean checkRemote) throws Exception {
        if (checkRemote) {
            try {
                URL u = new URL("https://api.github.com/repos/sikhsanf/EverydAI/releases/latest");
                HttpURLConnection conn = (HttpURLConnection) u.openConnection();
                conn.setRequestProperty("User-Agent", "KitaPelita-Android/" + currentVersion());
                conn.setRequestProperty("Accept", "application/vnd.github+json");
                conn.setConnectTimeout(6000);
                conn.setReadTimeout(6000);
                if (conn.getResponseCode() == 200) {
                    JSONObject rel = new JSONObject(readStream(conn.getInputStream()));
                    String tag = rel.optString("tag_name", "").replaceAll("^[vV]", "").trim();
                    String rName = rel.optString("name", "v" + tag).trim();
                    String rBody = rel.optString("body", "").trim();
                    String rDate = rel.optString("published_at", "");
                    if (rDate.length() >= 10) rDate = rDate.substring(0, 10);

                    String apkUrl = "";
                    String apkName = "";
                    JSONArray assets = rel.optJSONArray("assets");
                    if (assets != null) {
                        for (int i = 0; i < assets.length(); i++) {
                            JSONObject a = assets.optJSONObject(i);
                            if (a == null) continue;
                            String an = a.optString("name", "");
                            if (an.toLowerCase(Locale.ROOT).endsWith(".apk")) {
                                apkUrl = a.optString("browser_download_url", "");
                                apkName = an;
                                break;
                            }
                        }
                    }
                    latestVersion = tag;
                    latestApkUrl = apkUrl;
                    latestApkName = apkName;
                    latestReleaseTitle = rName;
                    latestReleaseBody = rBody;
                    latestReleaseDate = rDate;
                    updateAvailable = (!tag.isEmpty() && compareSemver(tag, currentVersion()) > 0 && !apkUrl.isEmpty());
                    updateOffline = false;
                } else {
                    updateOffline = true;
                }
            } catch (Exception e) {
                updateOffline = true;
            }
            lastCheckedAt = nowStr();
        }
        return new JSONObject()
                .put("ok", true)
                .put("version", currentVersion())
                .put("repo", "sikhsanf/EverydAI")
                .put("branch", "main")
                .put("installed_sha", "")
                .put("latest_sha", "")
                .put("latest_version", latestVersion)
                .put("latest_message", latestReleaseTitle)
                .put("latest_date", latestReleaseDate)
                .put("update_available", updateAvailable)
                .put("needs_restart", false)
                .put("offline", updateOffline)
                .put("last_checked_at", lastCheckedAt);
    }

    private JSONObject downloadAndInstallApkUpdate() throws Exception {
        if (latestApkUrl.isEmpty()) {
            buildUpdateStatus(true);
        }
        if (updateOffline || latestApkUrl.isEmpty()) {
            return new JSONObject()
                    .put("ok", false)
                    .put("error", "Tidak bisa menemukan APK rilis terbaru di GitHub. Pastikan internet aktif.")
                    .put("status", buildUpdateStatus(false));
        }
        File updatesDir = new File(appContext.getCacheDir(), "updates");
        updatesDir.mkdirs();
        File part = new File(updatesDir, "KitaPelita-update.apk.part");
        File target = new File(updatesDir, "KitaPelita-update.apk");
        HttpURLConnection conn = null;
        try {
            String curUrl = latestApkUrl;
            int redirects = 0;
            while (true) {
                conn = (HttpURLConnection) new URL(curUrl).openConnection();
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(15000);
                conn.setReadTimeout(60000);
                conn.setRequestProperty("User-Agent", "KitaPelita-Android/" + currentVersion());
                int code = conn.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    String loc = conn.getHeaderField("Location");
                    conn.disconnect();
                    if (loc == null || loc.isEmpty() || redirects++ >= 8) {
                        throw new IOException("Terlalu banyak redirect saat mengunduh APK.");
                    }
                    curUrl = loc.startsWith("/") ? (new URL(curUrl).getProtocol() + "://" + new URL(curUrl).getHost() + loc) : loc;
                    continue;
                }
                if (code != 200) throw new IOException("HTTP " + code + " saat mengunduh APK update.");
                break;
            }
            try (InputStream is = new BufferedInputStream(conn.getInputStream());
                 FileOutputStream fos = new FileOutputStream(part)) {
                byte[] buf = new byte[64 * 1024];
                int n;
                while ((n = is.read(buf)) != -1) fos.write(buf, 0, n);
            }
            if (target.exists()) target.delete();
            if (!part.renameTo(target)) throw new IOException("Gagal menyiapkan file APK update.");
            if (onInstallApk != null) onInstallApk.install(target);
            return new JSONObject()
                    .put("ok", true)
                    .put("mode", "android_installer")
                    .put("message", "Installer KitaPelita v" + latestVersion + " dibuka — tap Install untuk menyelesaikan update.")
                    .put("updated_files", 1)
                    .put("needs_restart", false)
                    .put("status", buildUpdateStatus(false));
        } catch (Exception e) {
            return new JSONObject()
                    .put("ok", false)
                    .put("error", "Gagal mengunduh update APK: " + e.getMessage())
                    .put("status", buildUpdateStatus(false));
        } finally {
            if (conn != null) conn.disconnect();
        }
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
        JSONObject out = new JSONObject()
                .put("ok", true)
                .put("version", currentVersion())
                .put("markdown", md)
                .put("sections", sections)
                .put("recent_commits", new JSONArray());
        if (updateAvailable && !latestVersion.isEmpty()) {
            out.put("upcoming_release", new JSONObject()
                    .put("version", latestVersion)
                    .put("title", latestReleaseTitle)
                    .put("body", latestReleaseBody)
                    .put("date", latestReleaseDate));
        }
        return out;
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

    // -----------------------------------------------------------------------
    // Local Memory & Custom Brief (memory.json)
    // -----------------------------------------------------------------------
    private final Object memoryLock = new Object();

    private File memoryFile() {
        return new File(baseDir, "memory.json");
    }

    private JSONObject loadMemoryRawLocked() {
        File f = memoryFile();
        if (!f.isFile()) {
            try {
                return new JSONObject().put("enabled", true).put("brief", "").put("items", new JSONArray());
            } catch (Exception ignored) {}
        }
        try {
            JSONObject raw = new JSONObject(readFile(f));
            boolean enabled = raw.optBoolean("enabled", true);
            String brief = raw.optString("brief", "").trim();
            if (brief.length() > 1500) brief = brief.substring(0, 1500);
            JSONArray itemsIn = raw.optJSONArray("items");
            JSONArray items = new JSONArray();
            if (itemsIn != null) {
                int cap = Math.min(itemsIn.length(), 40);
                for (int i = 0; i < cap; i++) {
                    JSONObject it = itemsIn.optJSONObject(i);
                    if (it == null) continue;
                    String txt = it.optString("text", "").trim();
                    if (txt.isEmpty()) continue;
                    if (txt.length() > 400) txt = txt.substring(0, 400);
                    String cat = it.optString("category", "profil").trim().toLowerCase(Locale.ROOT);
                    if (!"profil".equals(cat) && !"kerja".equals(cat) && !"preferensi".equals(cat) && !"harian".equals(cat)) {
                        cat = "profil";
                    }
                    String id = it.optString("id", "").trim();
                    if (id.isEmpty()) id = "mem_" + UUID.randomUUID().toString().substring(0, 8);
                    items.put(new JSONObject()
                            .put("id", id)
                            .put("text", txt)
                            .put("category", cat)
                            .put("created_at", it.optString("created_at", nowStr())));
                }
            }
            return new JSONObject().put("enabled", enabled).put("brief", brief).put("items", items);
        } catch (Exception e) {
            JSONObject fallback = new JSONObject();
            try { fallback.put("enabled", true).put("brief", "").put("items", new JSONArray()); } catch (Exception ignored) {}
            return fallback;
        }
    }

    private void saveMemoryRawLocked(JSONObject data) {
        try {
            File target = memoryFile();
            File tmp = new File(baseDir, "memory.json.tmp");
            writeFile(tmp, data.toString(2));
            if (!tmp.renameTo(target)) {
                writeFile(target, data.toString(2));
                tmp.delete();
            }
        } catch (Exception ignored) {}
    }

    private JSONObject getMemoryState() throws Exception {
        synchronized (memoryLock) {
            JSONObject data = loadMemoryRawLocked();
            JSONArray items = data.optJSONArray("items");
            if (items == null) items = new JSONArray();
            return new JSONObject()
                    .put("ok", true)
                    .put("enabled", data.optBoolean("enabled", true))
                    .put("brief", data.optString("brief", ""))
                    .put("items", items)
                    .put("count", items.length());
        }
    }

    private JSONObject getMemorySummary() throws Exception {
        synchronized (memoryLock) {
            JSONObject data = loadMemoryRawLocked();
            JSONArray items = data.optJSONArray("items");
            return new JSONObject()
                    .put("enabled", data.optBoolean("enabled", true))
                    .put("count", items != null ? items.length() : 0)
                    .put("has_brief", !data.optString("brief", "").trim().isEmpty());
        }
    }

    private JSONObject setMemoryBrief(String brief, Boolean enabled) throws Exception {
        synchronized (memoryLock) {
            JSONObject data = loadMemoryRawLocked();
            if (brief != null) {
                String clean = brief.trim();
                if (clean.length() > 1500) clean = clean.substring(0, 1500);
                data.put("brief", clean);
            }
            if (enabled != null) {
                data.put("enabled", enabled.booleanValue());
            }
            saveMemoryRawLocked(data);
        }
        return getMemoryState();
    }

    private JSONObject addMemoryItem(String text, String category) throws Exception {
        String clean = text == null ? "" : text.trim();
        if (clean.isEmpty()) {
            return new JSONObject().put("ok", false).put("error", "Isi memori tidak boleh kosong.");
        }
        if (clean.length() > 400) clean = clean.substring(0, 400);
        String cat = category == null ? "profil" : category.trim().toLowerCase(Locale.ROOT);
        if (!"profil".equals(cat) && !"kerja".equals(cat) && !"preferensi".equals(cat) && !"harian".equals(cat)) {
            cat = "profil";
        }
        JSONObject item = new JSONObject()
                .put("id", "mem_" + UUID.randomUUID().toString().substring(0, 8))
                .put("text", clean)
                .put("category", cat)
                .put("created_at", nowStr());
        synchronized (memoryLock) {
            JSONObject data = loadMemoryRawLocked();
            JSONArray existing = data.optJSONArray("items");
            JSONArray next = new JSONArray();
            next.put(item);
            if (existing != null) {
                for (int i = 0; i < existing.length() && next.length() < 40; i++) {
                    JSONObject old = existing.optJSONObject(i);
                    if (old != null) next.put(old);
                }
            }
            data.put("items", next);
            saveMemoryRawLocked(data);
        }
        JSONObject st = getMemoryState();
        st.put("item", item);
        return st;
    }

    private JSONObject deleteMemoryItem(String id, boolean clearAll) throws Exception {
        synchronized (memoryLock) {
            JSONObject data = loadMemoryRawLocked();
            if (clearAll) {
                data.put("items", new JSONArray());
            } else if (id != null && !id.isEmpty()) {
                JSONArray existing = data.optJSONArray("items");
                JSONArray next = new JSONArray();
                if (existing != null) {
                    for (int i = 0; i < existing.length(); i++) {
                        JSONObject it = existing.optJSONObject(i);
                        if (it != null && !id.equals(it.optString("id", ""))) next.put(it);
                    }
                }
                data.put("items", next);
            }
            saveMemoryRawLocked(data);
        }
        return getMemoryState();
    }

    private String buildMemoryPromptBlock() {
        synchronized (memoryLock) {
            JSONObject data = loadMemoryRawLocked();
            if (!data.optBoolean("enabled", true)) return "";
            String brief = data.optString("brief", "").trim();
            JSONArray items = data.optJSONArray("items");
            boolean hasItems = items != null && items.length() > 0;
            if (brief.isEmpty() && !hasItems) return "";
            StringBuilder sb = new StringBuilder("[BRIEF & MEMORI LOKAL PENGGUNA]");
            if (!brief.isEmpty()) {
                sb.append("\n\nInstruksi Khusus:\n").append(brief);
            }
            if (hasItems) {
                sb.append("\n\nFakta Tersimpan:");
                for (int i = 0; i < items.length(); i++) {
                    JSONObject it = items.optJSONObject(i);
                    if (it == null) continue;
                    String cat = it.optString("category", "profil");
                    String cap = cat.isEmpty() ? "Profil" : Character.toUpperCase(cat.charAt(0)) + cat.substring(1);
                    sb.append("\n- (").append(cap).append(") ").append(it.optString("text", ""));
                }
            }
            String out = sb.toString();
            return out.length() > 1500 ? out.substring(0, 1500) : out;
        }
    }
}
