#pragma once

// webviewer host: loopback HTTP + WebSocket server that owns the Player-mode
// world (scene pack, visibility policy, physics) and serves the static
// three.js front-end. Security boundary: binds 127.0.0.1 by default, every
// client is unprivileged and can only read the scene and send movement
// intents; mutating / Creator-mode messages are rejected as read-only.

#include "interactions.h"
#include "module_manager.h"
#include "player_world.h"
#include "scene.h"

#include <atomic>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace wv {

struct HostOptions {
    std::string pack_path;
    std::string library_root;
    std::string web_root;
    std::string bind_address{"127.0.0.1"};
    int port{8040};
    bool has_spawn{false};
    float spawn_x{0.0f};
    float spawn_y{0.0f};
    float spawn_yaw{0.0f};
    bool verbose{false};
    // Optional interaction sidecar (touch / seat / pay definitions). Empty =
    // auto-discover "<pack without extension>.interactions.json" next to the pack.
    std::string interactions_path;
    // Optional shared token. When non-empty, /api/*, /assets/* and /ws/player
    // require it (X-WebViewer-Token header or ?token= query). The host generates
    // one automatically when binding a non-loopback address without --token.
    std::string auth_token;
    bool generated_token{false};
    // Optional extensions directory (Edge-extension-style sidecar modules).
    // Empty = no extensions. Missing directory = zero extensions, not an error.
    std::string extensions_dir;
    std::string ext_log_dir;  // empty = $XDG_RUNTIME_DIR/webviewer-ext or /tmp/webviewer-ext-<uid>
    std::string ext_data_dir; // empty = $XDG_DATA_HOME/webviewer/ext-data or ~/.local/share/webviewer/ext-data
    // Local Python Second Life login/region gateway (gateway/sl_login_gateway.py).
    // The browser only talks to the host under /sl-api/*; the host reverse-proxies
    // to this loopback port. 0 disables the proxy (503 sl_gateway_disabled).
    int sl_gateway_port{8789};
};

class Host {
public:
    Host() = default;
    ~Host();

    bool start(const HostOptions& options, std::string& out_error);
    void stop();
    // Async-signal-safe: only flips the stop flag; the run loop exits on its next poll wake-up.
    void requestStop() { stop_.store(true, std::memory_order_relaxed); }
    // Blocking event loop. Returns the process exit code.
    int run();

    int port() const { return bound_port_; }
    const SceneRuntime& scene() const { return scene_; }
    const PlayerWorld& world() const { return world_; }
    const InteractionMap& interactions() const { return interactions_; }
    const std::string& authToken() const { return options_.auth_token; }
    const ModuleManager& modules() const { return modules_; }

private:
    struct WsClient {
        int fd{-1};
        bool handshaken{false};
        bool close_after_flush{false};
        // Multi-client session layer (#1 無頭常駐 + 跨端接管): every connection
        // carries a stable id and a role. Only the single "controller" may send
        // movement / chat / touch / sit / pay; "standby" is a second device that
        // can take over; "spectate" is a read-only share link that never can.
        std::string client_id;
        std::string role{"standby"};
        bool spectate_requested{false};
        std::vector<uint8_t> inbuf;
        std::string fragment;
        uint8_t fragment_opcode{0};
        bool fragment_open{false};
    };

    struct HttpRequest {
        std::string method;
        std::string path;
        std::string query;
        std::map<std::string, std::string> headers;
        std::string body;
    };

    struct HttpResponse {
        int status{200};
        std::string content_type{"application/json; charset=utf-8"};
        std::string body;
        std::vector<std::pair<std::string, std::string>> extra_headers;
    };

    HttpResponse handleExtensionApi(const HttpRequest& req);
    HttpResponse proxyExtension(const HttpRequest& req);
    HttpResponse proxySlGateway(const HttpRequest& req);
    void handleAcceptedConnection(int fd);
    bool readHttpRequest(int fd, HttpRequest& out);
    HttpResponse routeHttp(const HttpRequest& req);
    HttpResponse serveStatic(const std::string& path);
    HttpResponse jsonResponse(int status, const std::string& body);
    void sendHttpResponse(int fd, const HttpResponse& resp);

    void readClientFrames(WsClient& client);
    void handleClientMessage(WsClient& client, const std::string& text);
    void sendJson(WsClient& client, const json::Value& value);
    void sendFrame(WsClient& client, uint8_t opcode, const std::string& payload);
    void dropClient(size_t index);
    void broadcastState();
    void tick(float dt);
    bool sendAll(int fd, const char* data, size_t len);
    static bool sendAllTimeout(int fd, const char* data, size_t len, int timeout_ms);
    json::Value buildHelloOk(const WsClient& client) const;
    json::Value buildState() const;
    json::Value buildError(const std::string& code, const std::string& message) const;

    // Session layer: controller election, cross-device takeover (WS message +
    // POST /api/session/takeover), read-only spectator connections.
    WsClient* findClient(const std::string& client_id);
    const WsClient* findController() const;
    bool hasController() const;
    void assignRoleOnHello(WsClient& client, bool request_spectate);
    bool performTakeover(WsClient& client);
    void broadcastSession(const std::string& reason, const std::string& message_for_new_controller,
                          const std::string& message_for_others);
    json::Value buildSessionInfo() const;
    HttpResponse handleSessionTakeover(const HttpRequest& req);

    // Player-mode interaction handlers (all authority stays in the host).
    void handleChat(WsClient& client, const json::Value& msg);
    void handleTouch(WsClient& client, const json::Value& msg);
    void handleSit(WsClient& client, const json::Value& msg);
    void handleStand(WsClient& client);
    void handlePay(WsClient& client, const json::Value& msg);
    void broadcastJson(const json::Value& value);
    void broadcastChat(bool from_object, const std::string& entity, const std::string& name, const std::string& text);
    json::Value buildWalletJson() const;
    bool tokenAuthorized(const std::string& header_token, const std::string& query) const;

    struct ChatEntry {
        double time_ms{0.0};
        bool from_object{false};
        std::string entity;
        std::string name;
        std::string text;
    };

    HostOptions options_;
    ModuleManager modules_;
    SceneRuntime scene_;
    PlayerWorld world_;
    InteractionMap interactions_;
    int wallet_balance_{0};
    uint64_t pay_receipt_seq_{0};
    double last_chat_ms_{-1e9};
    std::vector<ChatEntry> chat_log_;
    std::string web_root_canonical_;
    int listen_fd_{-1};
    int bound_port_{0};
    std::atomic<bool> stop_{false};
    bool running_{false};
    std::vector<WsClient> clients_;
    uint64_t next_client_seq_{0};
    double server_time_ms_{0.0};
};

} // namespace wv