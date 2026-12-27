#include "webviewer/host.h"

#include "webviewer/json.h"
#include "webviewer/ws.h"

#include <arpa/inet.h>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fcntl.h>
#include <fstream>
#include <iterator>
#include <netinet/in.h>
#include <random>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <thread>
#include <unistd.h>

namespace wv {

namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

namespace {

constexpr size_t kMaxHeaderBytes = 32 * 1024;
constexpr size_t kMaxBodyBytes = 1024 * 1024;
constexpr size_t kMaxStaticFileBytes = 64ull * 1024 * 1024;
constexpr const char* kProtocol = "webviewer-player/1";

std::string toLower(std::string s)
{
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return s;
}

std::string trim(const std::string& s)
{
    size_t b = 0, e = s.size();
    while (b < e && (s[b] == ' ' || s[b] == '\t' || s[b] == '\r' || s[b] == '\n')) ++b;
    while (e > b && (s[e - 1] == ' ' || s[e - 1] == '\t' || s[e - 1] == '\r' || s[e - 1] == '\n')) --e;
    return s.substr(b, e - b);
}

bool startsWith(const std::string& s, const char* prefix)
{
    const size_t n = std::strlen(prefix);
    return s.size() >= n && s.compare(0, n, prefix) == 0;
}

int hexVal(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

std::string urlDecode(const std::string& s)
{
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '%' && i + 2 < s.size()) {
            const int hi = hexVal(s[i + 1]);
            const int lo = hexVal(s[i + 2]);
            if (hi >= 0 && lo >= 0) {
                out.push_back(static_cast<char>((hi << 4) | lo));
                i += 2;
                continue;
            }
        }
        if (s[i] == '+') {
            out.push_back(' ');
        } else {
            out.push_back(s[i]);
        }
    }
    return out;
}

std::string queryParam(const std::string& query, const std::string& key)
{
    size_t pos = 0;
    while (pos < query.size()) {
        size_t amp = query.find('&', pos);
        if (amp == std::string::npos) amp = query.size();
        const size_t eq = query.find('=', pos);
        if (eq != std::string::npos && eq < amp) {
            if (urlDecode(query.substr(pos, eq - pos)) == key) return urlDecode(query.substr(eq + 1, amp - eq - 1));
        }
        pos = amp + 1;
    }
    return std::string();
}

// Strip control characters and enforce a UTF-8 code-point boundary budget.
std::string sanitizeChatText(const std::string& in, size_t max_bytes)
{
    std::string out;
    out.reserve(std::min(in.size(), max_bytes));
    size_t i = 0;
    while (i < in.size()) {
        const unsigned char c = static_cast<unsigned char>(in[i]);
        if (c < 0x80) {
            if (c < 0x20 || c == 0x7F) {
                if (out.size() + 1 <= max_bytes) out.push_back(' ');
                ++i;
                continue;
            }
            if (out.size() + 1 > max_bytes) break;
            out.push_back(static_cast<char>(c));
            ++i;
            continue;
        }
        size_t len = 0;
        uint32_t cp = 0;
        if ((c & 0xE0) == 0xC0) { len = 2; cp = c & 0x1F; }
        else if ((c & 0xF0) == 0xE0) { len = 3; cp = c & 0x0F; }
        else if ((c & 0xF8) == 0xF0) { len = 4; cp = c & 0x07; }
        if (len == 0 || i + len > in.size()) { ++i; continue; } // invalid lead/truncated sequence
        bool ok = true;
        for (size_t k = 1; k < len; ++k) {
            const unsigned char cc = static_cast<unsigned char>(in[i + k]);
            if ((cc & 0xC0) != 0x80) { ok = false; break; }
            cp = (cp << 6) | (cc & 0x3F);
        }
        if (!ok) { ++i; continue; }
        // Reject overlong encodings, surrogates and out-of-range code points.
        if ((len == 2 && cp < 0x80) || (len == 3 && cp < 0x800) || (len == 4 && cp < 0x10000) || cp > 0x10FFFF ||
            (cp >= 0xD800 && cp <= 0xDFFF)) {
            ++i;
            continue;
        }
        if (out.size() + len > max_bytes) break;
        out.append(in, i, len);
        i += len;
    }
    return out;
}

float distanceToBox(const float p[3], const float mn[3], const float mx[3])
{
    float d2 = 0.0f;
    for (int i = 0; i < 3; ++i) {
        const float v = p[i] < mn[i] ? mn[i] - p[i] : (p[i] > mx[i] ? p[i] - mx[i] : 0.0f);
        d2 += v * v;
    }
    return std::sqrt(d2);
}

// Slab test; returns nearest entry distance >= 0 within [0, maxT].
bool rayBox(const float o[3], const float d[3], const float mn[3], const float mx[3], float maxT, float& tHit)
{
    float tmin = 0.0f;
    float tmax = maxT;
    for (int i = 0; i < 3; ++i) {
        if (std::fabs(d[i]) < 1e-8f) {
            if (o[i] < mn[i] || o[i] > mx[i]) return false;
        } else {
            float t1 = (mn[i] - o[i]) / d[i];
            float t2 = (mx[i] - o[i]) / d[i];
            if (t1 > t2) std::swap(t1, t2);
            tmin = std::max(tmin, t1);
            tmax = std::min(tmax, t2);
            if (tmin > tmax) return false;
        }
    }
    tHit = tmin;
    return true;
}

std::string generateToken()
{
    std::random_device rd;
    static const char* hex = "0123456789abcdef";
    std::string out;
    for (int i = 0; i < 32; ++i) out.push_back(hex[rd() & 0xF]);
    return out;
}

bool isLoopbackBind(const std::string& addr)
{
    return addr == "127.0.0.1" || addr == "localhost" || addr == "::1" || addr.rfind("127.", 0) == 0;
}

const char* statusText(int status)
{
    switch (status) {
    case 101: return "Switching Protocols";
    case 200: return "OK";
    case 204: return "No Content";
    case 400: return "Bad Request";
    case 404: return "Not Found";
    case 405: return "Method Not Allowed";
    case 409: return "Conflict";
    case 413: return "Payload Too Large";
    case 426: return "Upgrade Required";
    case 500: return "Internal Server Error";
    case 502: return "Bad Gateway";
    case 503: return "Service Unavailable";
    default: return "Error";
    }
}

std::string contentTypeForPath(const std::string& path)
{
    const size_t dot = path.find_last_of('.');
    const std::string ext = dot == std::string::npos ? std::string() : toLower(path.substr(dot));
    if (ext == ".html" || ext == ".htm") return "text/html; charset=utf-8";
    if (ext == ".js" || ext == ".mjs") return "text/javascript; charset=utf-8";
    if (ext == ".css") return "text/css; charset=utf-8";
    if (ext == ".json") return "application/json; charset=utf-8";
    if (ext == ".png") return "image/png";
    if (ext == ".jpg" || ext == ".jpeg") return "image/jpeg";
    if (ext == ".webp") return "image/webp";
    if (ext == ".svg") return "image/svg+xml";
    if (ext == ".ico") return "image/x-icon";
    if (ext == ".glb") return "model/gltf-binary";
    if (ext == ".gltf") return "model/gltf+json";
    if (ext == ".wasm") return "application/wasm";
    if (ext == ".txt" || ext == ".md") return "text/plain; charset=utf-8";
    return "application/octet-stream";
}

bool setNonBlocking(int fd)
{
    const int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0) return false;
    return fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

void setTimeouts(int fd, int recv_ms, int send_ms)
{
    timeval r{recv_ms / 1000, (recv_ms % 1000) * 1000};
    timeval s{send_ms / 1000, (send_ms % 1000) * 1000};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &r, sizeof(r));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &s, sizeof(s));
}

} // namespace

Host::~Host()
{
    stop();
}

void Host::stop()
{
    stop_.store(true);
    // Extension sidecars live in their own process groups; never leave them behind.
    modules_.shutdown();
    for (auto& c : clients_) {
        if (c.fd >= 0) {
            close(c.fd);
            c.fd = -1;
        }
    }
    clients_.clear();
    if (listen_fd_ >= 0) {
        close(listen_fd_);
        listen_fd_ = -1;
    }
}

bool Host::start(const HostOptions& options, std::string& out_error)
{
    options_ = options;
    if (options_.pack_path.empty()) {
        out_error = "--pack <file.inrealm> is required";
        return false;
    }
    if (options_.web_root.empty()) {
        out_error = "--web-root is required";
        return false;
    }
    bool replaced = false;
    if (!scene_.loadPack(options_.pack_path, options_.library_root, out_error, &replaced)) {
        out_error = "failed to load scene pack: " + out_error;
        return false;
    }

    // Player-mode interaction map: explicit --interactions, or an auto-discovered
    // sidecar next to the pack file, or generic defaults (every model touchable).
    {
        std::string ipath = options_.interactions_path;
        const bool explicit_path = !ipath.empty();
        if (!explicit_path) {
            const fs::path pp(options_.pack_path);
            ipath = (pp.parent_path() / (pp.stem().string() + ".interactions.json")).string();
        }
        std::error_code iec;
        if (fs::is_regular_file(ipath, iec)) {
            std::ifstream in(ipath, std::ios::binary);
            if (!in) {
                out_error = "cannot open interactions file: " + ipath;
                return false;
            }
            const std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
            json::Value doc;
            std::string perr;
            if (text.size() > 1024 * 1024 || !json::parse(text, doc, perr)) {
                out_error = "interactions file is not valid JSON: " + ipath + " (" + perr + ")";
                return false;
            }
            if (!interactions_.loadFromJson(doc, scene_, out_error)) {
                out_error = "interactions file " + ipath + ": " + out_error;
                return false;
            }
        } else if (explicit_path) {
            out_error = "interactions file not found: " + ipath;
            return false;
        } else {
            interactions_ = InteractionMap::defaultsForScene(scene_);
        }
    }
    wallet_balance_ = interactions_.startingBalance();
    pay_receipt_seq_ = 0;
    last_chat_ms_ = -1e9;
    chat_log_.clear();

    // Non-loopback binds (PC streaming to a phone on the LAN) always require a token.
    if (!isLoopbackBind(options_.bind_address)) {
        if (options_.auth_token.empty()) {
            options_.auth_token = generateToken();
            options_.generated_token = true;
        }
    }

    std::error_code ec;
    web_root_canonical_ = fs::weakly_canonical(options_.web_root, ec).string();
    if (ec || !fs::is_directory(web_root_canonical_)) {
        out_error = "web root is not a directory: " + options_.web_root;
        return false;
    }

    const float sx = options_.has_spawn ? options_.spawn_x : std::numeric_limits<float>::quiet_NaN();
    const float sy = options_.has_spawn ? options_.spawn_y : std::numeric_limits<float>::quiet_NaN();
    if (!world_.init(scene_, sx, sy, options_.spawn_yaw, out_error)) {
        out_error = "failed to initialise player world: " + out_error;
        return false;
    }

    listen_fd_ = socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd_ < 0) {
        out_error = std::string("socket() failed: ") + std::strerror(errno);
        return false;
    }
    int one = 1;
    setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(options_.port < 0 ? 0 : options_.port));
    if (inet_pton(AF_INET, options_.bind_address.c_str(), &addr.sin_addr) != 1) {
        out_error = "invalid --bind address: " + options_.bind_address;
        close(listen_fd_);
        listen_fd_ = -1;
        return false;
    }
    if (bind(listen_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        out_error = std::string("bind() failed: ") + std::strerror(errno);
        close(listen_fd_);
        listen_fd_ = -1;
        return false;
    }
    if (listen(listen_fd_, 16) != 0) {
        out_error = std::string("listen() failed: ") + std::strerror(errno);
        close(listen_fd_);
        listen_fd_ = -1;
        return false;
    }
    socklen_t alen = sizeof(addr);
    if (getsockname(listen_fd_, reinterpret_cast<sockaddr*>(&addr), &alen) != 0) {
        out_error = "getsockname() failed";
        close(listen_fd_);
        listen_fd_ = -1;
        return false;
    }
    bound_port_ = ntohs(addr.sin_port);
    setNonBlocking(listen_fd_);
    stop_.store(false);
    running_ = true;

    // Edge-extension-style optional modules: scan, validate, start autostart ones.
    if (!options_.extensions_dir.empty()) {
        std::string eerr;
        if (!modules_.init(options_.extensions_dir, options_.ext_log_dir, options_.ext_data_dir, eerr)) {
            std::fprintf(stderr, "[host] extensions unavailable (%s): continuing with core modules only\n", eerr.c_str());
        } else {
            modules_.autostart();
            if (options_.verbose) {
                std::fprintf(stderr, "[host] extensions: %zu loaded from %s\n", modules_.size(),
                             modules_.extensionsDir().c_str());
            }
        }
    }
    return true;
}

int Host::run()
{
    using namespace std::chrono_literals;
    const auto tick_dt = std::chrono::microseconds(1000000 / 30);
    auto next_tick = Clock::now();
    auto last_tick = Clock::now();

    while (!stop_.load()) {
        std::vector<pollfd> fds;
        fds.reserve(clients_.size() + 1);
        fds.push_back(pollfd{listen_fd_, POLLIN, 0});
        for (const auto& c : clients_) fds.push_back(pollfd{c.fd, POLLIN, 0});
        const size_t old_count = clients_.size();

        auto now = Clock::now();
        auto wait_ms = std::chrono::duration_cast<std::chrono::milliseconds>(next_tick - now).count();
        int timeout = static_cast<int>(wait_ms);
        if (timeout < 1) timeout = 1;
        if (timeout > 50) timeout = 50;

        const int pr = poll(fds.data(), fds.size(), timeout);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }

        if (fds[0].revents & POLLIN) {
            for (;;) {
                const int cfd = accept(listen_fd_, nullptr, nullptr);
                if (cfd < 0) break;
                handleAcceptedConnection(cfd);
            }
        }

        for (size_t i = 0; i < old_count; ++i) {
            if (clients_.size() <= i || clients_[i].fd < 0) continue;
            if (fds[1 + i].revents & (POLLIN | POLLHUP | POLLERR)) {
                readClientFrames(clients_[i]);
            }
        }

        // Drop closed clients. If the controller vanished, held input stops and
        // any standby device is told it can take over (no silent auto-promotion).
        bool controller_dropped = false;
        for (size_t i = 0; i < clients_.size();) {
            if (clients_[i].fd < 0) {
                if (clients_[i].handshaken && clients_[i].role == "controller") controller_dropped = true;
                clients_.erase(clients_.begin() + static_cast<std::ptrdiff_t>(i));
            } else {
                ++i;
            }
        }
        if (controller_dropped) {
            world_.clearInput();
            broadcastSession("controller_offline", "", "主控端已离线 · 可接管控制权");
        }
        if (!hasController()) world_.clearInput();

        now = Clock::now();
        if (now >= next_tick) {
            const float dt = std::chrono::duration<float>(now - last_tick).count();
            last_tick = now;
            tick(dt);
            next_tick = now + tick_dt;
        }
    }

    running_ = false;
    stop();
    return 0;
}

void Host::tick(float dt)
{
    if (dt <= 0.0f || dt > 1.0f) dt = 1.0f / 30.0f;
    modules_.poll();
    server_time_ms_ += static_cast<double>(dt) * 1000.0;
    world_.step(dt);
    broadcastState();
}

void Host::handleAcceptedConnection(int fd)
{
    setTimeouts(fd, 1500, 2000);
    HttpRequest req;
    if (!readHttpRequest(fd, req)) {
        close(fd);
        return;
    }
    const bool wants_ws = req.headers.count("upgrade") && toLower(req.headers.at("upgrade")) == "websocket";
    if (wants_ws) {
        if (req.method != "GET" || req.path != "/ws/player") {
            sendHttpResponse(fd, jsonResponse(404, "{\"error\":\"not_found\"}"));
            close(fd);
            return;
        }
        {
            const auto th = req.headers.find("x-webviewer-token");
            const std::string hdr = th != req.headers.end() ? th->second : std::string();
            if (!tokenAuthorized(hdr, req.query)) {
                sendHttpResponse(fd, jsonResponse(401, "{\"error\":\"unauthorized\"}"));
                close(fd);
                return;
            }
        }
        const auto it = req.headers.find("sec-websocket-key");
        const auto vit = req.headers.find("sec-websocket-version");
        if (it == req.headers.end() || it->second.empty() || vit == req.headers.end() || vit->second != "13") {
            sendHttpResponse(fd, jsonResponse(426, "{\"error\":\"websocket_upgrade_required\"}"));
            close(fd);
            return;
        }
        const std::string accept = ws::acceptKey(it->second);
        const std::string resp = "HTTP/1.1 101 Switching Protocols\r\n"
                                 "Upgrade: websocket\r\n"
                                 "Connection: Upgrade\r\n"
                                 "Sec-WebSocket-Accept: " + accept + "\r\n\r\n";
        if (!sendAllTimeout(fd, resp.data(), resp.size(), 2000)) {
            close(fd);
            return;
        }
        setNonBlocking(fd);
        WsClient client;
        client.fd = fd;
        client.client_id = "c" + std::to_string(++next_client_seq_);
        client.spectate_requested = queryParam(req.query, "spectate") == "1";
        client.role = client.spectate_requested ? "spectate" : "standby";
        if (options_.verbose) {
            std::fprintf(stderr, "[host] websocket client connected (fd=%d id=%s spectate=%d)\n", fd,
                         client.client_id.c_str(), client.spectate_requested ? 1 : 0);
        }
        clients_.push_back(std::move(client));
        return;
    }

    HttpResponse resp = routeHttp(req);
    sendHttpResponse(fd, resp);
    close(fd);
}

bool Host::readHttpRequest(int fd, HttpRequest& out)
{
    std::string buf;
    buf.reserve(1024);
    char tmp[4096];
    size_t header_end = std::string::npos;
    while (header_end == std::string::npos) {
        const ssize_t n = recv(fd, tmp, sizeof(tmp), 0);
        if (n <= 0) return false;
        buf.append(tmp, static_cast<size_t>(n));
        if (buf.size() > kMaxHeaderBytes) return false;
        header_end = buf.find("\r\n\r\n");
    }
    const std::string head = buf.substr(0, header_end);
    const std::string rest = buf.substr(header_end + 4);

    size_t line_end = head.find("\r\n");
    const std::string request_line = line_end == std::string::npos ? head : head.substr(0, line_end);
    {
        const size_t s1 = request_line.find(' ');
        const size_t s2 = s1 == std::string::npos ? std::string::npos : request_line.find(' ', s1 + 1);
        if (s1 == std::string::npos || s2 == std::string::npos) return false;
        out.method = request_line.substr(0, s1);
        const std::string target = request_line.substr(s1 + 1, s2 - s1 - 1);
        const size_t q = target.find('?');
        if (q == std::string::npos) {
            out.path = target;
        } else {
            out.path = target.substr(0, q);
            out.query = target.substr(q + 1);
        }
    }
    size_t pos = line_end == std::string::npos ? head.size() : line_end + 2;
    while (pos < head.size()) {
        size_t eol = head.find("\r\n", pos);
        if (eol == std::string::npos) eol = head.size();
        const std::string line = head.substr(pos, eol - pos);
        pos = eol + 2;
        const size_t colon = line.find(':');
        if (colon == std::string::npos) continue;
        out.headers[toLower(trim(line.substr(0, colon)))] = trim(line.substr(colon + 1));
    }

    size_t content_length = 0;
    if (const auto it = out.headers.find("content-length"); it != out.headers.end()) {
        try {
            content_length = static_cast<size_t>(std::stoull(it->second));
        } catch (...) {
            return false;
        }
        if (content_length > kMaxBodyBytes) return false;
    }
    out.body = rest;
    while (out.body.size() < content_length) {
        const ssize_t n = recv(fd, tmp, sizeof(tmp), 0);
        if (n <= 0) return false;
        out.body.append(tmp, static_cast<size_t>(n));
        if (out.body.size() > kMaxBodyBytes) return false;
    }
    if (out.body.size() > content_length) out.body.resize(content_length);
    return true;
}

Host::HttpResponse Host::jsonResponse(int status, const std::string& body)
{
    HttpResponse r;
    r.status = status;
    r.content_type = "application/json; charset=utf-8";
    r.body = body;
    return r;
}

bool Host::tokenAuthorized(const std::string& header_token, const std::string& query) const
{
    if (options_.auth_token.empty()) return true;
    std::string supplied = header_token;
    if (supplied.empty()) supplied = queryParam(query, "token");
    if (supplied.size() != options_.auth_token.size()) return false;
    unsigned char diff = 0;
    for (size_t i = 0; i < supplied.size(); ++i) {
        diff |= static_cast<unsigned char>(supplied[i] ^ options_.auth_token[i]);
    }
    return diff == 0;
}

Host::HttpResponse Host::routeHttp(const HttpRequest& req)
{
    // Player mode stays read-only for core APIs; only the extension namespaces
    // accept POST — /api/extensions/* for the module manager and /ext/<id>/* so
    // a running sidecar can expose its own mutating endpoints (e.g. marketplace
    // sandbox purchase). Everything else (/api/*, /assets/*) stays read-only.
    const bool isExtensionsPath = req.path == "/api/extensions" || startsWith(req.path, "/api/extensions/");
    const bool isExtProxyPath = startsWith(req.path, "/ext/");
    // POST /api/session/takeover is the only core POST: it switches which
    // already-connected device owns the controller role (still token-guarded).
    const bool isTakeoverPath = req.path == "/api/session/takeover";
    // /sl-api/* proxies the local Python Second Life gateway. Only the fixed
    // login/logout/enter endpoints accept POST; no arbitrary gateway paths.
    const bool isSlApiPath = startsWith(req.path, "/sl-api/");
    const bool isSlPostPath = req.path == "/sl-api/sl/login" ||
                              req.path == "/sl-api/sl/enter" ||
                              req.path == "/sl-api/sl/logout" ||
                              req.path == "/sl-api/sl/chat" ||
                              req.path == "/sl-api/sl/control" ||
                              req.path == "/sl-api/sl/touch" ||
                              req.path == "/sl-api/sl/sit" ||
                              req.path == "/sl-api/sl/teleport" ||
                              req.path == "/sl-api/sl/teleport/lure" ||
                              req.path == "/sl-api/sl/teleport/slurl" ||
                              req.path == "/sl-api/sl/teleport/home" ||
                              req.path == "/sl-api/sl/pay/prepare" ||
                              req.path == "/sl-api/sl/pay" ||
                              req.path == "/sl-api/sl/dialog/reply" ||
                              req.path == "/sl-api/sl/im";
    if (req.method != "GET" && req.method != "HEAD" &&
        !(req.method == "POST" && (isExtensionsPath || isExtProxyPath || isTakeoverPath || isSlPostPath))) {
        return jsonResponse(405, "{\"error\":\"method_not_allowed\",\"message\":\"Player mode is read-only (only /api/extensions/*, /ext/*, /api/session/takeover and /sl-api/sl/{login,enter,logout} accept POST)\"}");
    }
    if (startsWith(req.path, "/api/") || startsWith(req.path, "/assets/") ||
        startsWith(req.path, "/ext/") || isSlApiPath) {
        const auto th = req.headers.find("x-webviewer-token");
        const std::string hdr = th != req.headers.end() ? th->second : std::string();
        if (!tokenAuthorized(hdr, req.query)) return jsonResponse(401, "{\"error\":\"unauthorized\"}");
    }
    if (isExtensionsPath) return handleExtensionApi(req);
    if (startsWith(req.path, "/ext/")) return proxyExtension(req);
    if (isSlApiPath) return proxySlGateway(req);
    if (req.path == "/favicon.ico") {
        HttpResponse r;
        r.status = 204;
        return r;
    }
    if (req.path == "/api/health") {
        return jsonResponse(200, "{\"ok\":true,\"app\":\"webviewer\"}");
    }
    if (req.path == "/api/session/info") {
        return jsonResponse(200, buildSessionInfo().dump());
    }
    if (req.path == "/api/session/takeover") {
        return handleSessionTakeover(req);
    }
    if (req.path == "/api/session") {
        json::Value out = json::Value::objectValue();
        out["app"] = json::Value::stringValue("webviewer");
        out["protocol"] = json::Value::stringValue(kProtocol);
        out["mode"] = json::Value::stringValue("local");
        out["playerMode"] = json::Value::stringValue("player");
        out["readOnly"] = json::Value::booleanValue(true);
        out["player"] = json::Value::objectValue();
        out["player"]["name"] = json::Value::stringValue(interactions_.playerName());
        json::Value features = json::Value::arrayValue();
        for (const char* f : {"walk", "chat", "touch", "sit", "pay", "spectate", "takeover"}) features.push(json::Value::stringValue(f));
        out["features"] = std::move(features);
        json::Value scene = json::Value::objectValue();
        scene["id"] = json::Value::stringValue(scene_.sceneId());
        scene["title"] = json::Value::stringValue(scene_.title());
        scene["formatVersion"] = json::Value::numberValue(scene_.formatVersion());
        out["scene"] = std::move(scene);
        return jsonResponse(200, out.dump());
    }
    if (req.path == "/api/scene") {
        json::Value api = scene_.toApiJson();
        json::Value inter = interactions_.toApiJson();
        inter["wallet"]["balance"] = json::Value::numberValue(wallet_balance_);
        api["interactions"] = std::move(inter);
        return jsonResponse(200, api.dump());
    }
    if (startsWith(req.path, "/assets/")) {
        const std::string rel = req.path.substr(std::strlen("/assets/"));
        hybridworld::inrealm::local_pack::LocalSceneAsset asset;
        if (!scene_.findAsset(rel, asset)) {
            return jsonResponse(404, "{\"error\":\"asset_not_found\"}");
        }
        const fs::path full = fs::path(scene_.installDir()) / rel;
        std::error_code ec;
        if (!fs::is_regular_file(full, ec)) {
            return jsonResponse(404, "{\"error\":\"asset_not_found\"}");
        }
        const uintmax_t sz = fs::file_size(full, ec);
        if (ec || sz > kMaxStaticFileBytes) return jsonResponse(404, "{\"error\":\"asset_unavailable\"}");
        std::ifstream in(full, std::ios::binary);
        if (!in) return jsonResponse(404, "{\"error\":\"asset_unavailable\"}");
        HttpResponse r;
        r.status = 200;
        r.content_type = contentTypeForPath(rel);
        r.body.resize(static_cast<size_t>(sz));
        if (sz > 0) in.read(r.body.data(), static_cast<std::streamsize>(sz));
        r.extra_headers.emplace_back("Cache-Control", "no-cache");
        return r;
    }
    if (startsWith(req.path, "/api/")) {
        return jsonResponse(404, "{\"error\":\"not_found\"}");
    }
    return serveStatic(req.path);
}

// ---- Edge-extension-style module control API ----
// GET  /api/extensions                    -> locked core modules + extension inventory
// POST /api/extensions/<id>/enable        -> spawn process group, wait for /health
// POST /api/extensions/<id>/disable       -> SIGTERM/SIGKILL process group, "点灭即杀"
// POST /api/extensions/<id>/restart       -> kill process group then spawn again
Host::HttpResponse Host::handleExtensionApi(const HttpRequest& req)
{
    if (req.path == "/api/extensions" || req.path == "/api/extensions/") {
        if (req.method != "GET" && req.method != "HEAD") {
            return jsonResponse(405, "{\"error\":\"method_not_allowed\"}");
        }
        return jsonResponse(200, modules_.listJson().dump());
    }
    if (req.method != "POST") {
        return jsonResponse(405, "{\"error\":\"method_not_allowed\"}");
    }
    const std::string rest = req.path.substr(std::strlen("/api/extensions/"));
    const size_t slash = rest.find('/');
    if (slash == std::string::npos) return jsonResponse(404, "{\"error\":\"not_found\"}");
    const std::string id = rest.substr(0, slash);
    const std::string action = rest.substr(slash + 1);
    bool id_shape_ok = !id.empty() && id.size() <= 40;
    for (char c : id) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.';
        if (!ok) id_shape_ok = false;
    }
    if (!id_shape_ok || (action != "enable" && action != "disable" && action != "restart")) {
        return jsonResponse(404, "{\"error\":\"not_found\"}");
    }

    std::string err_code;
    bool ok = false;
    if (action == "enable") {
        ok = modules_.enable(id, err_code);
    } else if (action == "disable") {
        ok = modules_.disable(id, err_code);
    } else {
        ok = modules_.restart(id, err_code);
    }

    json::Value out = json::Value::objectValue();
    out["ok"] = json::Value::booleanValue(ok);
    out["id"] = json::Value::stringValue(id);
    out["action"] = json::Value::stringValue(action);
    const json::Value st = modules_.statusJson(id);
    if (!st.isNull()) out["extension"] = st;

    if (ok) {
        return jsonResponse(200, out.dump());
    }
    out["error"] = json::Value::stringValue(err_code);
    std::string detail = err_code;
    if (!st.isNull()) {
        if (const json::Value* e = st.find("lastError"); e && e->isString() && !e->string.empty()) detail = e->string;
    }
    out["message"] = json::Value::stringValue(detail);
    int status = 500;
    if (err_code == "unknown_extension") status = 404;
    else if (err_code == "core_module_locked" || err_code == "invalid_manifest") status = 400;
    else if (err_code == "already_running") status = 409;
    return jsonResponse(status, out.dump());
}

// Reverse proxy for extension HTTP endpoints: the browser only ever talks to
// the host (/ext/<id>/...); the host injects the per-extension secret token.
Host::HttpResponse Host::proxyExtension(const HttpRequest& req)
{
    const std::string rest = req.path.substr(std::strlen("/ext/"));
    const size_t slash = rest.find('/');
    const std::string id = slash == std::string::npos ? rest : rest.substr(0, slash);
    const std::string sub = slash == std::string::npos ? std::string("/") : rest.substr(slash);
    if (!ModuleManager::isValidExtensionId(id) || modules_.isCoreModule(id)) {
        return jsonResponse(404, "{\"error\":\"unknown_extension\"}");
    }
    if (!modules_.hasExtension(id)) {
        return jsonResponse(404, "{\"error\":\"unknown_extension\",\"id\":\"" + id + "\"}");
    }
    const int port = modules_.portOf(id);
    if (port <= 0 || !modules_.isRunning(id)) {
        return jsonResponse(503, "{\"error\":\"extension_not_running\",\"id\":\"" + id + "\",\"state\":\"" +
                                     modules_.stateOf(id) + "\"}");
    }
    std::string target = sub;
    if (!req.query.empty()) target += "?" + req.query;

    std::vector<std::pair<std::string, std::string>> headers;
    headers.emplace_back("X-WV-Ext-Token", modules_.tokenOf(id));
    if (const auto it = req.headers.find("content-type"); it != req.headers.end() && it->second.size() <= 128) {
        headers.emplace_back("Content-Type", it->second);
    }
    headers.emplace_back("Accept", "application/json");

    SimpleHttpResponse mr;
    std::string ep_err;
    const std::string fwd_method = req.method == "HEAD" ? std::string("GET") : req.method;
    if (!loopbackHttpRequest(port, fwd_method, target, headers, req.body, mr, ep_err, 3000)) {
        std::string body = "{\"error\":\"extension_unreachable\",\"id\":\"" + id + "\",\"message\":\"" + ep_err + "\"}";
        return jsonResponse(502, body);
    }
    HttpResponse r;
    r.status = mr.status;
    r.content_type = mr.content_type.empty() ? "application/json; charset=utf-8" : mr.content_type;
    r.body = std::move(mr.body);
    r.extra_headers.emplace_back("Cache-Control", "no-store");
    r.extra_headers.emplace_back("X-WebViewer-Extension", id);
    return r;
}

// Reverse proxy for the local Python Second Life gateway: browser talks only
// to the token-guarded host (/sl-api/*), host forwards to loopback gateway.
Host::HttpResponse Host::proxySlGateway(const HttpRequest& req)
{
    if (options_.sl_gateway_port <= 0) {
        return jsonResponse(503, "{\"error\":\"sl_gateway_disabled\",\"message\":\"Second Life login gateway proxy is disabled\"}");
    }
    // Only the gateway's documented API surface is reachable.
    static const char* kGetPaths[] = {"/health", "/sl/session/status", "/sl/region/status", "/sl/world/snapshot", "/sl/world/terrain", "/sl/texture", "/sl/mesh", "/sl/money/balance", "/sl/pay/price", "/sl/inventory/tree", "/sl/inventory/folder", "/sl/social/friends", "/sl/media/parcel"};
    static const char* kPostPaths[] = {"/sl/login", "/sl/enter", "/sl/logout", "/sl/chat", "/sl/control", "/sl/touch", "/sl/sit", "/sl/teleport", "/sl/teleport/lure", "/sl/teleport/slurl", "/sl/teleport/home", "/sl/pay/prepare", "/sl/pay", "/sl/dialog/reply", "/sl/im"};
    const std::string suffix = req.path.substr(std::strlen("/sl-api"));
    bool allowed = false;
    if (req.method == "GET" || req.method == "HEAD") {
        for (const char* p : kGetPaths) if (suffix == p) allowed = true;
    } else if (req.method == "POST") {
        for (const char* p : kPostPaths) if (suffix == p) allowed = true;
    }
    if (!allowed) return jsonResponse(404, "{\"error\":\"not_found\"}");

    std::string target = suffix;
    if (!req.query.empty()) target += "?" + req.query;
    std::vector<std::pair<std::string, std::string>> headers;
    if (const auto it = req.headers.find("content-type"); it != req.headers.end() && it->second.size() <= 128) {
        headers.emplace_back("Content-Type", it->second);
    } else if (req.method == "POST") {
        headers.emplace_back("Content-Type", "application/json");
    }
    headers.emplace_back("Accept", "application/json");

    SimpleHttpResponse mr;
    std::string gw_err;
    // /sl/enter waits for UDP RegionHandshake + CAPS; allow up to 40s.
    const int timeout_ms = suffix == "/sl/enter" ? 40000 : (suffix == "/sl/login" ? 25000 : 5000);
    if (!loopbackHttpRequest(options_.sl_gateway_port, req.method, target, headers, req.body, mr, gw_err, timeout_ms)) {
        return jsonResponse(503, "{\"error\":\"sl_gateway_unreachable\",\"message\":\"Second Life login gateway is not running on 127.0.0.1:"
                                     + std::to_string(options_.sl_gateway_port) + "\"}");
    }
    HttpResponse r;
    r.status = mr.status;
    r.content_type = mr.content_type.empty() ? "application/json; charset=utf-8" : mr.content_type;
    r.body = std::move(mr.body);
    r.extra_headers.emplace_back("Cache-Control", "no-store");
    return r;
}

Host::HttpResponse Host::serveStatic(const std::string& path)
{
    std::string clean = path == "/" ? std::string("/index.html") : path;
    if (clean.find('\\') != std::string::npos || clean.find('\0') != std::string::npos) {
        return jsonResponse(400, "{\"error\":\"bad_path\"}");
    }
    // Split segments, reject traversal / empty dot segments.
    std::vector<std::string> segments;
    size_t pos = 0;
    while (pos < clean.size()) {
        size_t slash = clean.find('/', pos);
        if (slash == std::string::npos) slash = clean.size();
        const std::string seg = urlDecode(clean.substr(pos, slash - pos));
        if (!seg.empty()) {
            if (seg == "." || seg == ".." || seg.find('/') != std::string::npos) {
                return jsonResponse(400, "{\"error\":\"bad_path\"}");
            }
            segments.push_back(seg);
        }
        pos = slash + 1;
    }
    fs::path full = fs::path(web_root_canonical_);
    for (const auto& s : segments) full /= s;
    std::error_code ec;
    const fs::path canon = fs::weakly_canonical(full, ec);
    if (ec) return jsonResponse(404, "{\"error\":\"not_found\"}");
    const std::string canon_str = canon.string();
    if (canon_str != web_root_canonical_ &&
        !startsWith(canon_str, (web_root_canonical_ + "/").c_str())) {
        return jsonResponse(400, "{\"error\":\"bad_path\"}");
    }
    if (!fs::is_regular_file(canon, ec)) return jsonResponse(404, "{\"error\":\"not_found\"}");
    const uintmax_t sz = fs::file_size(canon, ec);
    if (ec || sz > kMaxStaticFileBytes) return jsonResponse(404, "{\"error\":\"not_found\"}");
    std::ifstream in(canon, std::ios::binary);
    if (!in) return jsonResponse(404, "{\"error\":\"not_found\"}");
    HttpResponse r;
    r.status = 200;
    r.content_type = contentTypeForPath(canon_str);
    r.body.resize(static_cast<size_t>(sz));
    if (sz > 0) in.read(r.body.data(), static_cast<std::streamsize>(sz));
    r.extra_headers.emplace_back("Cache-Control", "no-cache");
    r.extra_headers.emplace_back("X-Content-Type-Options", "nosniff");
    return r;
}

bool Host::sendAll(int fd, const char* data, size_t len)
{
    size_t sent = 0;
    while (sent < len) {
        const ssize_t n = send(fd, data + sent, len - sent, MSG_NOSIGNAL);
        if (n > 0) {
            sent += static_cast<size_t>(n);
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            pollfd pfd{fd, POLLOUT, 0};
            const int pr = poll(&pfd, 1, 500);
            if (pr <= 0) return false;
            continue;
        }
        return false;
    }
    return true;
}

bool Host::sendAllTimeout(int fd, const char* data, size_t len, int timeout_ms)
{
    size_t sent = 0;
    const auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
    while (sent < len) {
        const ssize_t n = send(fd, data + sent, len - sent, MSG_NOSIGNAL);
        if (n > 0) {
            sent += static_cast<size_t>(n);
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (Clock::now() > deadline) return false;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            pollfd pfd{fd, POLLOUT, 0};
            poll(&pfd, 1, 100);
            continue;
        }
        return false;
    }
    return true;
}

void Host::sendHttpResponse(int fd, const HttpResponse& resp)
{
    std::string out = "HTTP/1.1 " + std::to_string(resp.status) + " " + statusText(resp.status) + "\r\n";
    out += "Content-Type: " + resp.content_type + "\r\n";
    out += "Content-Length: " + std::to_string(resp.body.size()) + "\r\n";
    out += "Connection: close\r\n";
    for (const auto& kv : resp.extra_headers) out += kv.first + ": " + kv.second + "\r\n";
    out += "\r\n";
    out += resp.body;
    sendAllTimeout(fd, out.data(), out.size(), 5000);
}

void Host::sendFrame(WsClient& client, uint8_t opcode, const std::string& payload)
{
    if (client.fd < 0) return;
    const std::string frame = ws::encodeFrame(opcode, payload);
    if (!sendAll(client.fd, frame.data(), frame.size())) {
        close(client.fd);
        client.fd = -1;
    }
}

void Host::sendJson(WsClient& client, const json::Value& value)
{
    sendFrame(client, ws::kOpText, value.dump());
}

json::Value Host::buildError(const std::string& code, const std::string& message) const
{
    json::Value v = json::Value::objectValue();
    v["type"] = json::Value::stringValue("error");
    v["code"] = json::Value::stringValue(code);
    v["message"] = json::Value::stringValue(message);
    return v;
}

json::Value Host::buildHelloOk(const WsClient& client) const
{
    using json::Value;
    const PlayerState st = world_.state();
    Value out = Value::objectValue();
    out["type"] = Value::stringValue("hello_ok");
    out["protocol"] = Value::stringValue(kProtocol);
    out["serverTimeMs"] = Value::numberValue(server_time_ms_);
    out["tickRate"] = Value::numberValue(PlayerWorld::kTickRate);
    {
        Value session = Value::objectValue();
        session["mode"] = Value::stringValue("local");
        session["playerMode"] = Value::stringValue("player");
        session["readOnly"] = Value::booleanValue(true);
        session["multiClient"] = Value::booleanValue(true);
        session["role"] = Value::stringValue(client.role);
        session["clientId"] = Value::stringValue(client.client_id);
        session["spectate"] = Value::booleanValue(client.role == "spectate");
        const WsClient* ctrl = findController();
        session["controllerClientId"] = Value::stringValue(ctrl ? ctrl->client_id : std::string());
        session["controllerConnected"] = Value::booleanValue(ctrl != nullptr);
        out["session"] = std::move(session);
    }
    {
        Value player = Value::objectValue();
        player["name"] = Value::stringValue(interactions_.playerName());
        out["player"] = std::move(player);
        out["wallet"] = buildWalletJson();
    }
    {
        Value scene = Value::objectValue();
        scene["id"] = Value::stringValue(scene_.sceneId());
        scene["title"] = Value::stringValue(scene_.title());
        scene["formatVersion"] = Value::numberValue(scene_.formatVersion());
        out["scene"] = std::move(scene);
    }
    {
        Value spawn = Value::objectValue();
        spawn["x"] = Value::numberValue(st.x);
        spawn["y"] = Value::numberValue(st.y);
        spawn["z"] = Value::numberValue(st.z);
        spawn["yaw"] = Value::numberValue(st.yaw);
        out["spawn"] = std::move(spawn);
    }
    {
        Value world = Value::objectValue();
        Value anchor = Value::arrayValue();
        anchor.push(Value::numberValue(scene_.anchorX()));
        anchor.push(Value::numberValue(scene_.anchorY()));
        anchor.push(Value::numberValue(scene_.anchorZ()));
        world["anchor"] = std::move(anchor);
        Value bounds = Value::objectValue();
        Value bmin = Value::arrayValue();
        bmin.push(Value::numberValue(scene_.minX()));
        bmin.push(Value::numberValue(scene_.minY()));
        Value bmax = Value::arrayValue();
        bmax.push(Value::numberValue(scene_.maxX()));
        bmax.push(Value::numberValue(scene_.maxY()));
        bounds["min"] = std::move(bmin);
        bounds["max"] = std::move(bmax);
        world["bounds"] = std::move(bounds);
        world["eyeHeight"] = Value::numberValue(world_.eyeHeight());
        world["ceilingZ"] = Value::numberValue(world_.ceilingZ());
        out["world"] = std::move(world);
    }
    Value layers = Value::arrayValue();
    for (const auto& layer : scene_.layers()) {
        Value lv = Value::objectValue();
        lv["name"] = Value::stringValue(layer.name);
        lv["minZ"] = Value::numberValue(layer.min_z);
        lv["maxZ"] = Value::numberValue(layer.max_z);
        Value poly = Value::arrayValue();
        for (const auto& pt : layer.polygon_xy) {
            Value p = Value::arrayValue();
            p.push(Value::numberValue(pt[0]));
            p.push(Value::numberValue(pt[1]));
            poly.push(std::move(p));
        }
        lv["polygon"] = std::move(poly);
        layers.push(std::move(lv));
    }
    out["layers"] = std::move(layers);
    return out;
}

Host::WsClient* Host::findClient(const std::string& client_id)
{
    for (auto& c : clients_) {
        if (c.client_id == client_id) return &c;
    }
    return nullptr;
}

const Host::WsClient* Host::findController() const
{
    for (const auto& c : clients_) {
        if (c.fd >= 0 && c.handshaken && c.role == "controller") return &c;
    }
    return nullptr;
}

bool Host::hasController() const
{
    return findController() != nullptr;
}

void Host::assignRoleOnHello(WsClient& client, bool request_spectate)
{
    if (request_spectate) {
        client.role = "spectate";
    } else if (!hasController()) {
        // First (or first after the previous controller left) active player
        // device becomes the controller, preserving the single-client flow.
        client.role = "controller";
    } else {
        client.role = "standby";
    }
}

bool Host::performTakeover(WsClient& client)
{
    if (client.role == "spectate") return false;
    if (client.role == "controller") {
        // Idempotent: just re-announce the current role to the requester.
        using json::Value;
        Value ev = Value::objectValue();
        ev["type"] = Value::stringValue("session");
        ev["event"] = Value::stringValue("takeover");
        ev["role"] = Value::stringValue("controller");
        ev["clientId"] = Value::stringValue(client.client_id);
        ev["controllerClientId"] = Value::stringValue(client.client_id);
        ev["controllerConnected"] = Value::booleanValue(true);
        ev["reason"] = Value::stringValue("takeover");
        ev["message"] = Value::stringValue("已接管控制权");
        sendJson(client, ev);
        return true;
    }
    bool demoted = false;
    for (auto& c : clients_) {
        if (&c == &client) continue;
        if (c.handshaken && c.role == "controller") {
            c.role = "standby";
            demoted = true;
        }
    }
    client.role = "controller";
    // Drop any held movement from the previous device so it cannot keep
    // drifting the avatar while the new device is still acquiring input.
    world_.clearInput();
    broadcastSession("takeover", "已接管控制权",
                     demoted ? "已切换到另一台设备 · 本端只读，可点击「接管控制权」切回"
                             : "另一台设备已接管控制权 · 本端只读，可点击「接管控制权」切回");
    return true;
}

void Host::broadcastSession(const std::string& reason, const std::string& message_for_controller,
                            const std::string& message_for_others)
{
    using json::Value;
    const WsClient* ctrl = findController();
    const std::string ctrl_id = ctrl ? ctrl->client_id : std::string();
    for (auto& c : clients_) {
        if (c.fd < 0 || !c.handshaken) continue;
        Value ev = Value::objectValue();
        ev["type"] = Value::stringValue("session");
        ev["event"] = Value::stringValue(reason);
        ev["role"] = Value::stringValue(c.role);
        ev["clientId"] = Value::stringValue(c.client_id);
        ev["controllerClientId"] = Value::stringValue(ctrl_id);
        ev["controllerConnected"] = Value::booleanValue(ctrl != nullptr);
        ev["reason"] = Value::stringValue(reason);
        ev["message"] = Value::stringValue(c.role == "controller" ? message_for_controller : message_for_others);
        sendJson(c, ev);
    }
}

json::Value Host::buildSessionInfo() const
{
    using json::Value;
    const WsClient* ctrl = findController();
    Value out = Value::objectValue();
    out["ok"] = Value::booleanValue(true);
    out["multiClient"] = Value::booleanValue(true);
    out["controllerClientId"] = Value::stringValue(ctrl ? ctrl->client_id : std::string());
    out["controllerConnected"] = Value::booleanValue(ctrl != nullptr);
    Value arr = Value::arrayValue();
    int spectators = 0;
    for (const auto& c : clients_) {
        if (c.role == "spectate") ++spectators;
        Value cv = Value::objectValue();
        cv["clientId"] = Value::stringValue(c.client_id);
        cv["role"] = Value::stringValue(c.role);
        cv["handshaken"] = Value::booleanValue(c.handshaken);
        cv["spectate"] = Value::booleanValue(c.role == "spectate");
        arr.push(std::move(cv));
    }
    out["clientCount"] = Value::numberValue(static_cast<double>(clients_.size()));
    out["spectatorCount"] = Value::numberValue(spectators);
    out["clients"] = std::move(arr);
    return out;
}

Host::HttpResponse Host::handleSessionTakeover(const HttpRequest& req)
{
    if (req.method != "POST") {
        return jsonResponse(405, "{\"error\":\"method_not_allowed\"}");
    }
    std::string target_id;
    if (!req.body.empty()) {
        json::Value body;
        std::string err;
        if (!json::parse(req.body, body, err) || !body.isObject()) {
            return jsonResponse(400, "{\"error\":\"bad_json\",\"message\":\"body must be a JSON object\"}");
        }
        if (const json::Value* v = body.find("clientId"); v && v->isString()) target_id = v->string;
    }
    if (target_id.empty()) {
        // Convenience: with exactly one connected non-spectator device, target it.
        std::vector<WsClient*> candidates;
        for (auto& c : clients_) {
            if (c.fd >= 0 && c.handshaken && c.role != "spectate") candidates.push_back(&c);
        }
        if (candidates.size() == 1) {
            target_id = candidates[0]->client_id;
        } else {
            return jsonResponse(400, "{\"error\":\"client_required\",\"message\":\"body {\\\"clientId\\\": ...} is required when several players are connected\"}");
        }
    }
    WsClient* client = findClient(target_id);
    if (!client || client->fd < 0) {
        return jsonResponse(404, "{\"error\":\"unknown_client\",\"message\":\"no connected client with that clientId\"}");
    }
    if (!client->handshaken) {
        return jsonResponse(409, "{\"error\":\"not_ready\",\"message\":\"client has not completed hello yet\"}");
    }
    if (client->role == "spectate") {
        return jsonResponse(409, "{\"error\":\"spectate_cannot_takeover\",\"message\":\"只读观战连接不能接管控制权\"}");
    }
    performTakeover(*client);
    json::Value out = buildSessionInfo();
    out["takenOverBy"] = json::Value::stringValue(target_id);
    return jsonResponse(200, out.dump());
}

json::Value Host::buildState() const
{
    using json::Value;
    const PlayerState& st = world_.state();
    Value out = Value::objectValue();
    out["type"] = Value::stringValue("state");
    out["seq"] = Value::numberValue(static_cast<double>(st.seq));
    out["serverTimeMs"] = Value::numberValue(server_time_ms_);
    Value pos = Value::arrayValue();
    pos.push(Value::numberValue(st.x));
    pos.push(Value::numberValue(st.y));
    pos.push(Value::numberValue(st.z));
    out["pos"] = std::move(pos);
    out["yaw"] = Value::numberValue(st.yaw);
    out["pitch"] = Value::numberValue(st.pitch);
    out["onGround"] = Value::booleanValue(st.on_ground);
    out["flying"] = Value::booleanValue(st.flying);
    out["sitting"] = Value::booleanValue(st.sitting);
    out["seatId"] = Value::stringValue(st.seat_id);
    out["eyeHeight"] = Value::numberValue(world_.eyeHeight());
    out["groundZ"] = Value::numberValue(world_.groundZAt(st.x, st.y));
    return out;
}

void Host::broadcastState()
{
    const json::Value st = buildState();
    const std::string payload = st.dump();
    bool any = false;
    for (auto& c : clients_) {
        if (c.fd < 0 || !c.handshaken) continue;
        any = true;
        const std::string frame = ws::encodeFrame(ws::kOpText, payload);
        if (!sendAll(c.fd, frame.data(), frame.size())) {
            close(c.fd);
            c.fd = -1;
        }
    }
    (void)any;
}

void Host::readClientFrames(WsClient& client)
{
    if (client.fd < 0) return;
    for (;;) {
        uint8_t buf[8192];
        const ssize_t n = recv(client.fd, buf, sizeof(buf), 0);
        if (n > 0) {
            client.inbuf.insert(client.inbuf.end(), buf, buf + n);
            if (client.inbuf.size() > ws::kMaxMessageBytes + 64) {
                sendFrame(client, ws::kOpClose, std::string("\x03\xF1", 2)); // 1009 message too big
                if (client.fd >= 0) {
                    close(client.fd);
                    client.fd = -1;
                }
                return;
            }
            continue;
        }
        if (n == 0) {
            close(client.fd);
            client.fd = -1;
            return;
        }
        if (errno == EINTR) continue;
        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
        close(client.fd);
        client.fd = -1;
        return;
    }

    size_t offset = 0;
    while (client.fd >= 0) {
        ws::Frame frame;
        std::string err;
        const ws::DecodeResult r = ws::decodeFrame(client.inbuf, offset, frame, err);
        if (r == ws::DecodeResult::NeedMore) break;
        if (r == ws::DecodeResult::Error) {
            std::fprintf(stderr, "[host] websocket protocol error: %s\n", err.c_str());
            sendFrame(client, ws::kOpClose, std::string("\x03\xEA", 2)); // 1002 protocol error
            if (client.fd >= 0) {
                close(client.fd);
                client.fd = -1;
            }
            return;
        }
        if (frame.opcode == ws::kOpPing) {
            sendFrame(client, ws::kOpPong, frame.payload);
        } else if (frame.opcode == ws::kOpPong) {
            // ignore
        } else if (frame.opcode == ws::kOpClose) {
            sendFrame(client, ws::kOpClose, frame.payload.substr(0, 2));
            if (client.fd >= 0) {
                close(client.fd);
                client.fd = -1;
            }
            return;
        } else if (frame.opcode == ws::kOpBinary) {
            sendFrame(client, ws::kOpClose, std::string("\x03\xEB", 2)); // 1003 unsupported data
            if (client.fd >= 0) {
                close(client.fd);
                client.fd = -1;
            }
            return;
        } else if (frame.opcode == ws::kOpText || frame.opcode == ws::kOpContinuation) {
            if (frame.opcode == ws::kOpText) {
                if (client.fragment_open) {
                    sendFrame(client, ws::kOpClose, std::string("\x03\xEA", 2));
                    if (client.fd >= 0) {
                        close(client.fd);
                        client.fd = -1;
                    }
                    return;
                }
                if (frame.fin) {
                    handleClientMessage(client, frame.payload);
                } else {
                    client.fragment = frame.payload;
                    client.fragment_opcode = ws::kOpText;
                    client.fragment_open = true;
                }
            } else {
                if (!client.fragment_open) {
                    sendFrame(client, ws::kOpClose, std::string("\x03\xEA", 2));
                    if (client.fd >= 0) {
                        close(client.fd);
                        client.fd = -1;
                    }
                    return;
                }
                client.fragment += frame.payload;
                if (client.fragment.size() > ws::kMaxMessageBytes) {
                    sendFrame(client, ws::kOpClose, std::string("\x03\xF1", 2));
                    if (client.fd >= 0) {
                        close(client.fd);
                        client.fd = -1;
                    }
                    return;
                }
                if (frame.fin) {
                    const std::string full = std::move(client.fragment);
                    client.fragment.clear();
                    client.fragment_open = false;
                    handleClientMessage(client, full);
                }
            }
        } else {
            sendFrame(client, ws::kOpClose, std::string("\x03\xEA", 2));
            if (client.fd >= 0) {
                close(client.fd);
                client.fd = -1;
            }
            return;
        }
    }
    if (offset > 0) client.inbuf.erase(client.inbuf.begin(), client.inbuf.begin() + static_cast<std::ptrdiff_t>(offset));
}

void Host::handleClientMessage(WsClient& client, const std::string& text)
{
    json::Value msg;
    std::string err;
    if (!json::parse(text, msg, err) || !msg.isObject()) {
        sendJson(client, buildError("bad_json", "message is not a JSON object"));
        return;
    }
    const std::string type = msg.find("type") ? msg.find("type")->text() : std::string();
    if (type.empty()) {
        sendJson(client, buildError("bad_message", "message.type is required"));
        return;
    }
    if (type == "hello") {
        const std::string proto = msg.find("protocol") ? msg.find("protocol")->text() : std::string();
        if (proto != kProtocol) {
            sendJson(client, buildError("bad_protocol", std::string("expected protocol ") + kProtocol));
            return;
        }
        bool request_spectate = client.spectate_requested;
        if (const json::Value* rv = msg.find("role"); rv && rv->isString() && rv->string == "spectate") {
            request_spectate = true;
        }
        if (client.handshaken) {
            // Re-hello on the same socket keeps its identity but re-syncs state.
            sendJson(client, buildHelloOk(client));
        } else {
            assignRoleOnHello(client, request_spectate);
            client.handshaken = true;
            sendJson(client, buildHelloOk(client));
        }
        sendJson(client, buildState());
        {
            using json::Value;
            Value log = Value::objectValue();
            log["type"] = Value::stringValue("chat_log");
            Value msgs = Value::arrayValue();
            for (const auto& e : chat_log_) {
                Value m = Value::objectValue();
                m["type"] = Value::stringValue("chat");
                m["channel"] = Value::stringValue("local");
                m["from"] = Value::stringValue(e.from_object ? "object" : "player");
                if (e.from_object) m["entity"] = Value::stringValue(e.entity);
                m["name"] = Value::stringValue(e.name);
                m["text"] = Value::stringValue(e.text);
                m["timeMs"] = Value::numberValue(e.time_ms);
                msgs.push(std::move(m));
            }
            log["messages"] = std::move(msgs);
            sendJson(client, log);
        }
        return;
    }
    if (type == "ping") {
        json::Value pong = json::Value::objectValue();
        pong["type"] = json::Value::stringValue("pong");
        if (const json::Value* t = msg.find("t")) pong["t"] = *t;
        sendJson(client, pong);
        return;
    }
    if (!client.handshaken) {
        sendJson(client, buildError("handshake_required", "send hello before other messages"));
        return;
    }
    if (type == "takeover") {
        if (client.role == "spectate") {
            sendJson(client, buildError("spectator_read_only", "只读观战连接不能接管控制权"));
            return;
        }
        performTakeover(client);
        return;
    }
    // Single-writer session rule: only the controller may mutate the world or
    // spend wallet balance. Standby devices and spectators are receive-only.
    const bool mutating = type == "input" || type == "chat" || type == "touch" || type == "sit" ||
                          type == "stand" || type == "pay";
    if (mutating && client.role != "controller") {
        if (client.role == "spectate") {
            sendJson(client, buildError("spectator_read_only",
                                        "只读观战模式不能发送 " + type + "（仅接收画面、状态与聊天）"));
        } else {
            sendJson(client, buildError("not_controller",
                                        "控制权已在另一台设备接管，本端为只读旁观；发送 takeover 或 POST /api/session/takeover 接管"));
        }
        return;
    }
    if (type == "input") {
        PlayerInput in;
        bool ok = true;
        if (const json::Value* move = msg.find("move")) {
            if (!move->isArray() || move->array.size() != 2 || !move->array[0].isNumber() ||
                !move->array[1].isNumber()) {
                ok = false;
            } else {
                in.move_forward = static_cast<float>(move->array[0].number);
                in.move_strafe = static_cast<float>(move->array[1].number);
            }
        }
        if (const json::Value* run = msg.find("run"); run && run->isBool()) in.run = run->boolean;
        if (const json::Value* look = msg.find("look")) {
            if (!look->isArray() || look->array.size() != 2 || !look->array[0].isNumber() ||
                !look->array[1].isNumber()) {
                ok = false;
            } else {
                in.look_dyaw = static_cast<float>(look->array[0].number);
                in.look_dpitch = static_cast<float>(look->array[1].number);
            }
        }
        if (const json::Value* jump = msg.find("jump")) in.jump = jump->flag(false);
        if (const json::Value* fly = msg.find("fly")) in.toggle_fly = fly->flag(false);
        if (const json::Value* vertical = msg.find("vertical"); vertical && vertical->isNumber()) {
            in.vertical = static_cast<float>(vertical->number);
        }
        if (!ok || !std::isfinite(in.move_forward) || !std::isfinite(in.move_strafe) ||
            !std::isfinite(in.look_dyaw) || !std::isfinite(in.look_dpitch) || !std::isfinite(in.vertical)) {
            sendJson(client, buildError("bad_input", "input fields have invalid types or values"));
            return;
        }
        world_.queueInput(in);
        return;
    }
    if (type == "chat") {
        handleChat(client, msg);
        return;
    }
    if (type == "touch") {
        handleTouch(client, msg);
        return;
    }
    if (type == "sit") {
        handleSit(client, msg);
        return;
    }
    if (type == "stand") {
        handleStand(client);
        return;
    }
    if (type == "pay") {
        handlePay(client, msg);
        return;
    }
    // Player mode is read-only: every other message type (edit/create/delete/
    // publish/...) is rejected. There is no Creator path in the webviewer.
    sendJson(client, buildError("read_only",
                                "Player mode is read-only: message type '" + type + "' is not permitted"));
}

json::Value Host::buildWalletJson() const
{
    using json::Value;
    Value w = Value::objectValue();
    w["currency"] = Value::stringValue(interactions_.currency());
    w["balance"] = Value::numberValue(wallet_balance_);
    return w;
}

void Host::broadcastJson(const json::Value& value)
{
    const std::string payload = value.dump();
    for (auto& c : clients_) {
        if (c.fd < 0 || !c.handshaken) continue;
        const std::string frame = ws::encodeFrame(ws::kOpText, payload);
        if (!sendAll(c.fd, frame.data(), frame.size())) {
            close(c.fd);
            c.fd = -1;
        }
    }
}

void Host::broadcastChat(bool from_object, const std::string& entity, const std::string& name, const std::string& text)
{
    ChatEntry e;
    e.time_ms = server_time_ms_;
    e.from_object = from_object;
    e.entity = entity;
    e.name = name;
    e.text = text;
    chat_log_.push_back(e);
    if (chat_log_.size() > 60) chat_log_.erase(chat_log_.begin(), chat_log_.begin() + (chat_log_.size() - 60));

    json::Value m = json::Value::objectValue();
    m["type"] = json::Value::stringValue("chat");
    m["channel"] = json::Value::stringValue("local");
    m["from"] = json::Value::stringValue(from_object ? "object" : "player");
    if (from_object) m["entity"] = json::Value::stringValue(entity);
    m["name"] = json::Value::stringValue(name);
    m["text"] = json::Value::stringValue(text);
    m["timeMs"] = json::Value::numberValue(e.time_ms);
    broadcastJson(m);
}

void Host::handleChat(WsClient& client, const json::Value& msg)
{
    const json::Value* tv = msg.find("text");
    if (!tv || !tv->isString()) {
        sendJson(client, buildError("bad_chat", "chat.text must be a string"));
        return;
    }
    std::string text = sanitizeChatText(tv->string, 240);
    text = trim(text);
    if (text.empty()) {
        sendJson(client, buildError("bad_chat", "chat text is empty"));
        return;
    }
    if (server_time_ms_ - last_chat_ms_ < 250.0) {
        sendJson(client, buildError("chat_too_fast", "please wait a moment between messages"));
        return;
    }
    last_chat_ms_ = server_time_ms_;
    broadcastChat(false, std::string(), interactions_.playerName(), text);
}

void Host::handleTouch(WsClient& client, const json::Value& msg)
{
    using json::Value;
    const PlayerState& st = world_.state();
    const float eye[3] = {st.x, st.y, st.z + world_.eyeHeight()};

    auto deliver = [&](const TouchSpec& t, float dist) {
        Value r = Value::objectValue();
        r["type"] = Value::stringValue("touch_result");
        r["ok"] = Value::booleanValue(true);
        r["action"] = Value::stringValue("touch");
        r["entity"] = Value::stringValue(t.entity);
        r["label"] = Value::stringValue(t.label);
        r["say"] = Value::stringValue(t.say);
        r["distance"] = Value::numberValue(dist);
        sendJson(client, r);
        if (!t.say.empty()) broadcastChat(true, t.entity, t.label, t.say);
    };
    auto fail = [&](const std::string& reason, const std::string& entity, const std::string& label, float dist) {
        Value r = Value::objectValue();
        r["type"] = Value::stringValue("touch_result");
        r["ok"] = Value::booleanValue(false);
        r["action"] = Value::stringValue("touch");
        r["reason"] = Value::stringValue(reason);
        if (!entity.empty()) r["entity"] = Value::stringValue(entity);
        if (!label.empty()) r["label"] = Value::stringValue(label);
        r["distance"] = Value::numberValue(dist);
        sendJson(client, r);
    };

    if (const json::Value* ev = msg.find("entity")) {
        if (!ev->isString()) {
            sendJson(client, buildError("bad_input", "touch.entity must be a string"));
            return;
        }
        if (ev->string.empty()) {
            // "entity": "" behaves like no entity: ray cast only.
        } else {
            const TouchSpec* t = interactions_.findTouch(ev->string);
            if (!t) {
                fail("not_touchable", ev->string, std::string(), 0.0f);
                return;
            }
            float dist = 0.0f;
            if (t->has_bounds) {
                dist = distanceToBox(eye, t->bounds_min, t->bounds_max);
            } else {
                dist = std::sqrt((eye[0] - t->center[0]) * (eye[0] - t->center[0]) +
                                 (eye[1] - t->center[1]) * (eye[1] - t->center[1]) +
                                 (eye[2] - t->center[2]) * (eye[2] - t->center[2]));
            }
            if (dist > t->distance) {
                fail("out_of_reach", t->entity, t->label, dist);
                return;
            }
            deliver(*t, dist);
            return;
        }
    }

    // No entity given: cast a ray from the player's eye along the view direction
    // and pick the nearest touchable model inside its touch distance.
    const float cp = std::cos(st.pitch);
    const float dir[3] = {cp * std::cos(st.yaw), cp * std::sin(st.yaw), std::sin(st.pitch)};
    const TouchSpec* best = nullptr;
    float best_t = 1e30f;
    for (const auto& t : interactions_.touchables()) {
        if (!t.has_bounds) continue;
        float th = 0.0f;
        if (rayBox(eye, dir, t.bounds_min, t.bounds_max, t.distance, th) && th < best_t) {
            best = &t;
            best_t = th;
        }
    }
    if (!best) {
        fail("nothing_in_reach", std::string(), std::string(), 0.0f);
        return;
    }
    deliver(*best, best_t);
}

void Host::handleSit(WsClient& client, const json::Value& msg)
{
    using json::Value;
    const PlayerState& st = world_.state();
    const SeatSpec* seat = nullptr;
    if (const json::Value* sv = msg.find("seat")) {
        if (!sv->isString()) {
            sendJson(client, buildError("bad_input", "sit.seat must be a string"));
            return;
        }
        if (!sv->string.empty()) {
            seat = interactions_.findSeat(sv->string);
            if (!seat) {
                sendJson(client, buildError("unknown_seat", "no such seat: " + sv->string));
                return;
            }
            const float dist = std::hypot(seat->pos[0] - st.x, seat->pos[1] - st.y);
            if (dist > seat->range && st.seat_id != seat->seat_id) {
                sendJson(client, buildError("seat_out_of_range", "too far from seat"));
                return;
            }
        }
    }
    if (!seat) {
        // Nearest seat whose horizontal reach contains the player (measured from
        // the current position; a seated player measures from their seat).
        float best = 1e30f;
        for (const auto& s : interactions_.seats()) {
            if (st.sitting && st.seat_id == s.seat_id) {
                seat = &s;
                break;
            }
            const float dist = std::hypot(s.pos[0] - st.x, s.pos[1] - st.y);
            if (dist <= s.range && dist < best) {
                best = dist;
                seat = &s;
            }
        }
        if (!seat) {
            sendJson(client, buildError("no_seat_in_range", "no seat within range"));
            return;
        }
    }
    std::string err;
    if (!world_.sitAt(seat->pos[0], seat->pos[1], seat->pos[2], seat->yaw, seat->eye_height, seat->seat_id, err)) {
        sendJson(client, buildError("sit_failed", err));
        return;
    }
    Value r = Value::objectValue();
    r["type"] = Value::stringValue("sit_result");
    r["ok"] = Value::booleanValue(true);
    r["seatId"] = Value::stringValue(seat->seat_id);
    r["entity"] = Value::stringValue(seat->entity);
    r["label"] = Value::stringValue(seat->label);
    broadcastJson(r);
    sendJson(client, buildState());
}

void Host::handleStand(WsClient& client)
{
    using json::Value;
    const bool was_sitting = world_.standUp();
    Value r = Value::objectValue();
    r["type"] = Value::stringValue("stand_result");
    r["ok"] = Value::booleanValue(was_sitting);
    if (!was_sitting) r["reason"] = Value::stringValue("not_sitting");
    sendJson(client, r);
    sendJson(client, buildState());
}

void Host::handlePay(WsClient& client, const json::Value& msg)
{
    using json::Value;
    auto fail = [&](const std::string& reason, const std::string& message) {
        Value r = Value::objectValue();
        r["type"] = Value::stringValue("pay_result");
        r["ok"] = Value::booleanValue(false);
        r["reason"] = Value::stringValue(reason);
        r["message"] = Value::stringValue(message);
        r["currency"] = Value::stringValue(interactions_.currency());
        r["balance"] = Value::numberValue(wallet_balance_);
        sendJson(client, r);
    };
    const json::Value* ev = msg.find("entity");
    if (!ev || !ev->isString() || ev->string.empty()) {
        fail("not_payable", "pay.entity is required");
        return;
    }
    const PayTargetSpec* target = interactions_.findPayTarget(ev->string);
    if (!target) {
        fail("not_payable", "this object does not accept payments");
        return;
    }
    const json::Value* av = msg.find("amount");
    if (!av || !av->isNumber() || !std::isfinite(av->number) || av->number < 1 ||
        av->number > static_cast<double>(target->max_amount) || std::floor(av->number) != av->number) {
        fail("bad_amount", "amount must be a whole number between 1 and " + std::to_string(target->max_amount));
        return;
    }
    const int amount = static_cast<int>(av->number);
    if (amount > wallet_balance_) {
        fail("insufficient_funds", "not enough " + interactions_.currency());
        return;
    }
    wallet_balance_ -= amount;
    ++pay_receipt_seq_;
    char rid[48];
    std::snprintf(rid, sizeof(rid), "rcpt_%06llu", static_cast<unsigned long long>(pay_receipt_seq_));

    Value r = Value::objectValue();
    r["type"] = Value::stringValue("pay_result");
    r["ok"] = Value::booleanValue(true);
    r["receiptId"] = Value::stringValue(rid);
    r["entity"] = Value::stringValue(target->entity);
    r["label"] = Value::stringValue(target->label);
    r["amount"] = Value::numberValue(amount);
    r["currency"] = Value::stringValue(interactions_.currency());
    r["balance"] = Value::numberValue(wallet_balance_);
    r["timeMs"] = Value::numberValue(server_time_ms_);
    broadcastJson(r);

    Value w = buildWalletJson();
    w["type"] = Value::stringValue("wallet");
    broadcastJson(w);

    // Object thank-you line in local chat (%amount replaced by the paid amount).
    std::string thanks = target->thank;
    const std::string token = "%amount";
    const std::string amount_str = std::to_string(amount);
    for (size_t pos = thanks.find(token); pos != std::string::npos; pos = thanks.find(token, pos + amount_str.size())) {
        thanks.replace(pos, token.size(), amount_str);
    }
    if (!thanks.empty()) broadcastChat(true, target->entity, target->label, thanks);
}

} // namespace wv