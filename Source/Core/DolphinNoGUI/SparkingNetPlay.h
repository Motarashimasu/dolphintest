// Copyright 2026 Dolphin-Sparking Project
// SPDX-License-Identifier: GPL-2.0-or-later

// A windowless NetPlay lobby for dolphin-emu-nogui.
//
// Implements NetPlay::NetPlayUI (the interface the Qt NetPlayDialog normally implements) and
// reports everything through SparkingIO events, so an external frontend can draw its own lobby.
// All public methods except the NetPlayUI overrides must be called on the host (main) thread.

#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <string>
#include <string_view>
#include <vector>

#include "Core/NetPlayClient.h"
#include "UICommon/NetPlayIndex.h"
#include "Core/NetPlayProto.h"
#include "Core/NetPlayServer.h"
#include "DolphinNoGUI/SparkingIO.h"

struct BootParameters;

namespace UICommon
{
class GameFile;
}

namespace Sparking
{
enum class AutoMap
{
  None,
  Wiimote,
  GameCube,
};

struct NetPlayOptions
{
  // Exactly one of these is set.
  std::optional<std::string> host_game_path;
  std::optional<std::string> join_target;  // traversal room code, or "ip:port"

  std::string nickname;
  std::vector<std::string> game_paths;  // candidate files used to match the host's game
  AutoMap automap = AutoMap::GameCube;
  // Folder holding battle-entry save states (e.g. "BT3-SingleBattle.sst"). Every peer must have
  // byte-identical copies; the host only sends the file name and its SHA-1.
  std::string state_dir;
  // Gecko codes per GameCube port (1-4). In netplay every other code is off; each player gets
  // only the codes for the port they end up on (e.g. a per-player splitscreen remover).
  std::map<int, std::vector<std::string>> port_gecko;
  // Also run the game's default-on codes (ini [Gecko_Enabled]) for everyone.
  bool gecko_defaults = true;
  // This PC's network link ("wired", "wireless", "virtual", "unknown"); empty = detect.
  std::string link;
  // The DRAGON NET account logged in on this PC ("" = none): told to the others ("account" in
  // the players event), so a friend joining the lobby can be announced.
  std::string account;
  // Host: list the lobby publicly on Dolphin's lobby server (see SparkingLobby.h).
  bool is_public = false;
  std::string mode = "any";       // "single", "team", "any": shown in the browser, and picks the
                                  // battle state from the game ini's [Sparking.Modes]
  std::string region = "NA";      // lobby server region: EA CN EU NA SA OC AF
  std::string public_address;     // direct hosting only: address others join (traversal: room code)
  // Joiner: watch only. Spectators never get a controller port (not even if a player leaves),
  // and run the default codes without any per-port code.
  bool spectate = false;
  // King of the Hill (see NetPlaySession::PumpKoth): the winner keeps / takes pad 1, the loser
  // goes to the back of the line and the next in line takes pad 2. Host: the lobby's format.
  // Joiner: joining while a set is being played waits and retries until it ends.
  bool koth = false;
  // Ranked (host): the King of the Hill set engine for exactly 2 players: no spectators, no
  // line, and no automatic next set (each set is one ranked match the host starts). Never on
  // Dolphin's lobby list (ranked lobbies are listed by the ranked server).
  bool ranked = false;
};

// Lobby size: 2 players (GameCube ports 1-2) and up to 2 spectators.
constexpr int MAX_PLAYERS = 2;
constexpr int MAX_SPECTATORS = 2;

// Connection quality from ping samples (one per second): average change between consecutive
// pings (jitter) plus the ping itself.
struct LinkQuality
{
  int jitter_ms = -1;      // -1 until there are enough samples
  std::string rating;      // "good", "ok", "poor", or "measuring"
};

// Name + SHA-1 of the battle state everyone should boot into.
struct BattleState
{
  std::string name;
  std::string sha1;
};

// Validates a state file name received over the network (no paths, no spaces, .sst or .sav).
bool IsSafeStateName(std::string_view name);
// SHA-1 of a file as lowercase hex, or nullopt if it can't be read.
std::optional<std::string> HashFile(const std::string& path);
// Fingerprint of a Wii game's save in the configured NAND (every file under title/.../data, with
// its relative path), or "missing" if there is no save.
std::string HashWiiSave(u64 title_id);

class NetPlaySession final : public NetPlay::NetPlayUI
{
public:
  NetPlaySession();
  ~NetPlaySession() override;

  // Host thread. Creates server (if hosting) + client. Emits "error" and returns false on failure.
  bool Start(const NetPlayOptions& options);
  // Host thread. Tears down client and server.
  void Shutdown();

  // Host thread, call ~10x/s while in the lobby: room code, player list, auto slot mapping.
  void Pump();
  // Host thread. Returns true if the command was recognised.
  bool HandleCommand(const Command& cmd);

  // Host thread. The netplay client asked us to boot a game; the caller should create a window,
  // boot it, and run the platform loop.
  std::unique_ptr<BootParameters> TakePendingBoot();
  // Host thread. Called once the platform loop has exited and the core is shut down.
  void OnGameEnded();

  bool WantsQuit() const { return m_quit; }
  bool IsKoth() const { return m_koth; }
  bool IsRanked() const { return m_ranked; }
  // The host refused us because a game is running (King of the Hill: wait for the set to end).
  bool JoinRefusedGameRunning() const { return m_refused_game_running; }
  // King of the Hill joiner: the host has put this player in the line.
  bool InKothLine() const { return m_in_koth_line; }
  bool IsSpectating() const { return m_spectate; }
  // Host thread. Players in the lobby, and this player's GameCube port (0 = none / spectator).
  int PlayerCount();
  // Public listing's player_count: players + 10 x spectators (see SparkingLobby.h).
  int ListingCount();
  int LocalGcPort();

  // Set by the frontend so netplay can stop a running game from any thread.
  void SetStopGameCallback(std::function<void()> cb) { m_stop_game_callback = std::move(cb); }

  // NetPlay::NetPlayUI
  void BootGame(const std::string& filename,
                std::unique_ptr<BootSessionData> boot_session_data) override;
  void StopGame() override;
  bool IsHosting() const override;

  void Update() override;
  void AppendChat(const std::string& msg) override;

  void OnMsgChangeGame(const NetPlay::SyncIdentifier& sync_identifier,
                       const std::string& netplay_name) override;
  void OnMsgChangeGBARom(int pad, const NetPlay::GBAConfig& config) override;
  void OnMsgStartGame() override;
  void OnMsgStopGame() override;
  void OnMsgPowerButton() override;
  void OnPlayerConnect(const std::string& player) override;
  void OnPlayerDisconnect(const std::string& player) override;
  void OnPadBufferChanged(u32 buffer) override;
  void OnHostInputAuthorityChanged(bool enabled) override;
  void OnDesync(u32 frame, const std::string& player) override;
  void OnConnectionLost() override;
  void OnConnectionError(const std::string& message) override;
  void OnTraversalError(Common::TraversalClient::FailureReason error) override;
  void OnTraversalStateChanged(Common::TraversalClient::State state) override;
  void OnGameStartAborted() override;
  void OnGolferChanged(bool is_golfer, const std::string& golfer_name) override;
  void OnTtlDetermined(u8 ttl) override;

  bool IsRecording() override;
  std::shared_ptr<const UICommon::GameFile>
  FindGameFile(const NetPlay::SyncIdentifier& sync_identifier,
               NetPlay::SyncIdentifierComparison* found = nullptr) override;
  std::string FindGBARomPath(const std::array<u8, 20>& hash, std::string_view title,
                             int device_number) override;
  void ShowGameDigestDialog(const std::string& title) override;
  void SetGameDigestProgress(int pid, int progress) override;
  void SetGameDigestResult(int pid, const std::string& result) override;
  void AbortGameDigest() override;

  void OnIndexAdded(bool success, std::string error) override;
  void OnIndexRefreshFailed(std::string error) override;

  void ShowChunkedProgressDialog(const std::string& title, u64 data_size,
                                 std::span<const int> players) override;
  void HideChunkedProgressDialog() override;
  void SetChunkedProgress(int pid, u64 progress) override;

  void SetHostWiiSyncData(std::vector<u64> titles, std::string redirect_folder) override;

private:
  // Battle-state sync. Control messages ride on NetPlay chat with a marker prefix, so no new
  // packet types are needed in Core; Sparking peers hide them from the chat log.
  void CmdBattleState(const std::string& arg);
  void SendControl(const std::string& body);
  void BroadcastBattleState();
  void HandleControlMessage(NetPlay::PlayerId from, const std::string& body);  // host thread
  void EmitBattleState();
  void SetLobbyCodes(const std::string& list);  // "Name A|Name B"
  // Host, between matches (Player Match lobbies): the lobby's mode (single / team): its battle
  // state and the public listing follow; everyone is told ("lobby_mode").
  void SetMode(const std::string& mode);
  std::vector<std::string> LobbyCodesFor(const UICommon::GameFile& game);
  std::string CodesMode();  // the lobby mode its codes go by (host: own; joiner: the host's)
  void BroadcastLobbyCodes();
  void EmitLobbyCodes();
  bool IsBattleStateReady();  // host: every current player verified the file

  // Save-data check: every player's netplay save must be byte-identical or the game desyncs.
  void BroadcastSaveCheck();  // host
  void EmitSaveData();
  bool IsSaveDataReady();  // host: every current player's save matches the host's
  u64 CurrentTitleID();
  std::shared_ptr<const UICommon::GameFile> CurrentGame();
  std::string LocalSetupFingerprint();  // "<save sha1>-<gecko sha1>"
  std::string StatePath(const std::string& name) const;

  void EmitPlayers();
  void EmitRoom();
  void ApplyAutoMap();
  void CmdStart(bool force);

  std::unique_ptr<NetPlay::NetPlayServer> m_server;
  std::unique_ptr<NetPlay::NetPlayClient> m_client;

  std::vector<std::shared_ptr<const UICommon::GameFile>> m_games;  // immutable after Start()
  AutoMap m_automap = AutoMap::GameCube;
  bool m_use_traversal = false;
  std::string m_nickname;

  std::mutex m_game_mutex;
  NetPlay::SyncIdentifier m_current_game;
  std::string m_current_game_name;
  bool m_has_current_game = false;

  std::unique_ptr<BootParameters> m_pending_boot;
  std::function<void()> m_stop_game_callback;

  std::atomic<bool> m_players_dirty{true};
  std::atomic<bool> m_game_running{false};
  std::atomic<bool> m_got_stop_request{false};
  bool m_quit = false;

  std::string m_state_dir;
  std::map<int, std::vector<std::string>> m_port_gecko;
  bool m_gecko_defaults = true;
  std::optional<BattleState> m_battle_state;       // guarded by m_game_mutex
  bool m_battle_state_local_ok = false;            // guarded by m_game_mutex
  std::map<NetPlay::PlayerId, std::string> m_state_acks;  // host: pid -> ok|missing|mismatch
  std::atomic<bool> m_rebroadcast_state{false};
  std::atomic<bool> m_rebroadcast_codes{false};
  std::atomic<bool> m_rebroadcast_mode{false};
  std::vector<std::string> m_lobby_codes;  // the host's optional codes switched on (m_game_mutex)

  std::string m_host_save_hash;                          // last hash the host announced
  std::string m_save_local_status;                       // client: ok|mismatch|missing
  std::map<NetPlay::PlayerId, std::string> m_save_acks;  // host: pid -> ok|mismatch|missing
  std::atomic<bool> m_rebroadcast_save{false};

  // Wired/Wi-Fi: every player detects its own adapter and tells the others ("link <type>").
  std::string m_local_link;
  std::mutex m_links_mutex;
  std::map<NetPlay::PlayerId, std::string> m_links;  // guarded by m_links_mutex
  std::atomic<bool> m_rebroadcast_link{true};

  // Roles ("role player|spectator" control message, sent with "link" on joining). Host: a
  // joiner gets a port only once its role is known (or after a few seconds for older builds),
  // and anyone over the 2 + 2 limit is told why and removed.
  bool m_spectate = false;
  std::map<NetPlay::PlayerId, std::string> m_roles;  // guarded by m_links_mutex
  std::string m_local_account;
  std::map<NetPlay::PlayerId, std::string> m_accounts;  // guarded by m_links_mutex
  std::map<NetPlay::PlayerId, std::string> m_names;  // last player list, guarded by m_links_mutex
  std::string RoleOf(NetPlay::PlayerId pid);
  std::string AccountOf(NetPlay::PlayerId pid);         // DRAGON NET account, "" = none           // "player", "spectator" or "pending"
  std::map<NetPlay::PlayerId, std::chrono::steady_clock::time_point> m_first_seen;  // host thread
  struct PendingKick
  {
    std::string reason;
    std::string name;  // player numbers get reused: only ever act on this same player
    std::chrono::steady_clock::time_point kick_at, next_notice;
  };
  std::map<NetPlay::PlayerId, PendingKick> m_kick_at;  // host thread
  std::atomic<bool> m_rejected{false};  // this joiner was turned away (netplay thread sets it)
  std::string m_reject_reason;          // guarded by m_links_mutex
  void RejectPlayer(NetPlay::PlayerId pid, std::string_view reason);  // host thread
  void PushHudPlayers();  // any thread: names' link icons per GameCube port
  std::string LinkOf(NetPlay::PlayerId pid);

  // Ping stability, sampled on the netplay thread whenever pings update (throttled to 1/s).
  std::mutex m_quality_mutex;
  std::map<NetPlay::PlayerId, std::vector<u32>> m_ping_samples;
  std::chrono::steady_clock::time_point m_last_ping_sample{};
  LinkQuality QualityOf(NetPlay::PlayerId pid, u32 current_ping);

  // Automatic pad buffer (host, "buffer auto"): the worst player's typical ping / 12, rounded
  // up. Chosen when the match starts, right after each KO, and during the fight once a new value
  // has held for 3 s ("live"; not with NEOcode).
  struct AutoBufferChoice
  {
    int buffer;
    u32 ping;     // worst player's typical ping (median of the last ~10 s)
    int jitter;
    int rollback_fields = 0;     // NEOcode: how far a rewind may go back (the hitch budget)
    double ms_per_field = 0;     // NEOcode: the slowest player's re-run time per field
  };
  std::optional<AutoBufferChoice> AutoBufferTarget();
  void ApplyAutoBuffer(std::string_view reason);  // host thread
  void PumpAutoBuffer();                          // host thread
  std::atomic<bool> m_auto_buffer{false};
  std::atomic<int> m_buffer{-1};  // last pad buffer Dolphin reported
  std::chrono::steady_clock::time_point m_live_next{};                         // host thread
  // NEOcode: each player's re-run speed (their "neospeed" reports; the host's own too), for the
  // automatic minimum buffer: the slowest PC decides how far a rewind may go back.
  struct NeoSpeed
  {
    double ms_per_field = 0;  // re-running one field (smoothed)
    double load_ms = 0;       // a rewind's state load (smoothed)
  };
  std::mutex m_neo_mutex;
  std::map<NetPlay::PlayerId, NeoSpeed> m_neo_speeds;   // m_neo_mutex
  std::atomic<int> m_neo_budget_ms{34};  // the hitch a rewind may cost (host: neo_budget)
  std::chrono::steady_clock::time_point m_neo_report_next{};  // host thread: neocode_speed event
  void NoteNeoSpeed(NetPlay::PlayerId pid, double ms_per_field, double load_ms);
  int NeoRollbackFields(double* ms_per_field = nullptr);
  std::optional<std::pair<int, std::chrono::steady_clock::time_point>> m_live_target;  // since when

  // NEOcode (Core/NeoCode.h), a hidden lobby setting: "netcode neocode|delay" (host), told to
  // everyone ("netcode ..." control message), used by the players' next match.
  std::atomic<bool> m_neocode{false};
  std::atomic<bool> m_rebroadcast_netcode{false};
  bool m_neocode_running = false;  // this match (host thread)
  NeoCode::Callbacks MakeNeoCodeCallbacks();
  // What the game did (events from the watcher / HUD), held until NEOcode says it's final, and
  // dropped when a rewind takes it back (emulated time stamps).
  struct HeldEvent
  {
    u64 ticks = 0;
    std::string line;
    std::function<void()> on_final;
  };
  std::mutex m_held_mutex;
  std::vector<HeldEvent> m_held;  // guarded by m_held_mutex
  void ReleaseHeld(u64 until_ticks);
  // Checksums of final states ("neosum <field> <checksum>"): ours and the others', compared.
  std::mutex m_sums_mutex;
  std::map<u64, u64> m_own_sums;                                     // guarded by m_sums_mutex
  std::map<u64, std::map<NetPlay::PlayerId, u64>> m_peer_sums;       // guarded by m_sums_mutex
  void CompareSums();                                                // with m_sums_mutex held
  // Each checksum's 64 KiB pieces (NeoCode::CHECKSUM_BLOCK): on the first mismatch of a match the
  // players send theirs ("neoblk") and each emits "neocode_diff": which pieces differ.
  std::map<u64, std::vector<u64>> m_own_blocks;                      // guarded by m_sums_mutex
  std::map<std::pair<u64, NetPlay::PlayerId>, std::vector<u64>> m_peer_blocks;  // m_sums_mutex
  bool m_blocks_sent = false;                                        // guarded by m_sums_mutex
  void SendBlocks(u64 field);                                        // with m_sums_mutex held
  void CompareBlocks(u64 field, NetPlay::PlayerId pid);              // with m_sums_mutex held
  int m_seen_results = 0;
  std::optional<std::chrono::steady_clock::time_point> m_auto_due, m_auto_deadline;
  // While a match runs the lobby loop is parked: a ticker hands PumpAutoBuffer to the host
  // thread (Core host jobs). `m_alive` keeps queued jobs from touching a destroyed session.
  void StartAutoTicker();
  void StopAutoTicker();
  std::thread m_auto_ticker;
  std::atomic<bool> m_ticking{false};
  std::shared_ptr<std::atomic<bool>> m_alive = std::make_shared<std::atomic<bool>>(true);

  // Public lobby (Dolphin lobby server).
  void UpdatePublicListing();  // host thread
  void ApplyModeBattleState();  // host thread, once
  bool m_public = false;
  std::string m_mode = "any";
  std::string m_region = "NA";
  std::string m_public_address;
  std::unique_ptr<NetPlayIndex> m_index;
  bool m_index_added = false;
  std::string m_host_game_name;  // host: netplay name of the game it opened with
  bool m_index_failed = false;
  bool m_mode_state_applied = false;
  // m_mode is written on the host thread (SetMode) and read there, and in BootGame (the netplay
  // thread) under this lock. m_seen_mode: a joiner's copy of the host's mode ("mode" messages).
  std::mutex m_mode_mutex;
  std::string m_seen_mode;
  // A mode change takes the public listing down; it's listed again (new name) from then on.
  std::chrono::steady_clock::time_point m_relist_at{};

  // King of the Hill (host runs it, everyone is told with "koth" control messages).
  //  - The line: m_line[0] holds pad 1 (the champion), m_line[1] pad 2 (the challenger), the
  //    rest wait for their turn without a pad (like spectators: pad 1's codes). Joiners go
  //    to the back. Watchers (--spectate) never get in line. Up to KOTH_MAX_PEOPLE in all.
  //  - A set is one boot: the host counts KOs per port (Single Battle: first to 2, Team Battle:
  //    1), then a few seconds after the deciding KO it stops the game, rotates the line (winner
  //    to the front, loser to the back), and starts the next set after a short break in which
  //    people can join (Dolphin lets nobody in while a game runs).
  //  - A set that ends undecided (someone pressed Stop) pauses the ladder until the host
  //    presses Start; if a pad holder left, the next set starts on its own.
  struct LineEntry
  {
    NetPlay::PlayerId pid;
    std::string name;  // player numbers get reused: an entry is only ever this same player
  };
  struct KothView
  {
    std::string state = "waiting";  // waiting, ready, next, playing, decided
    int cap = 2, streak = 0, next_in = 0;
    NetPlay::PlayerId champion = 0;
    std::array<int, 2> wins{};
    std::vector<NetPlay::PlayerId> line;
    std::string ToControl() const;
    static std::optional<KothView> Parse(const std::vector<std::string>& parts);
  };
  void KothMap(NetPlay::PadMappingArray& map, bool& changed,
               const std::vector<const NetPlay::Player*>& players);  // host, in ApplyAutoMap
  void PumpKoth();         // host thread, lobby and (via the ticker) during a set
  void OnSetEnded();       // host thread, after a set's game has stopped
  bool KothReadyToStart();  // host: everyone has the game, saves and battle state checked
  KothView CurrentKothView();
  void BroadcastKoth(bool force);  // host
  void EmitKoth(const KothView& view);
  bool m_koth = false;
  bool m_ranked = false;
  bool m_ranked_lobby = false;  // a ranked lobby (host or guest): its replays are the ranked ones
  std::atomic<int> m_seen_koth_cap{0};       // joiner: the set's win cap from the host
  std::vector<std::string> m_active_gecko;  // this player's Gecko codes this game (replays)
  int m_koth_cap = 2;
  std::vector<LineEntry> m_line;  // host thread (and host jobs on it)
  NetPlay::PlayerId m_champion = 0;
  int m_streak = 0;
  bool m_koth_paused = true;  // waits for the host's first Start
  bool m_set_live = false;    // a set's game is running (host)
  bool m_set_decided = false;
  int m_set_winner_port = 0;
  std::array<LineEntry, 2> m_set_players{};
  std::array<int, 2> m_set_base{}, m_set_wins{};
  std::optional<std::chrono::steady_clock::time_point> m_set_stop_at, m_next_set_at;
  std::string m_last_koth;
  std::chrono::steady_clock::time_point m_last_koth_send{};
  std::atomic<bool> m_refused_game_running{false};
  std::atomic<bool> m_koth_start_aborted{false};
  bool m_in_koth_line = false;
  // The players' own KO counts this set ("kothko <p1> <p2>" from the two on pads): the host
  // decides the set from them (and from its own game only if it's on a pad itself), so a host
  // waiting in line or a watcher whose game drifted can't miss a KO. [slot][port], slot 0 = pad 1.
  std::array<std::array<std::atomic<int>, 2>, 2> m_ko_reports{};
  std::array<int, 2> m_local_ko_base{};
  // Battle Lounge "Step down": players who asked to go to the back of the line (host thread).
  std::mutex m_step_down_mutex;
  std::vector<NetPlay::PlayerId> m_step_down;  // guarded by m_step_down_mutex
  void DecideSet(int winner_slot, const std::string& reason);  // host
  void KothStepDowns();                                        // host thread, in PumpKoth
  // Ranked: the host asks the other player before starting ("askstart" / "startanswer").
  std::atomic<bool> m_asked_start{false};

  std::string m_last_room_json;
  std::chrono::steady_clock::time_point m_last_player_emit{};
  // NEOcode: this PC's re-run speed, smoothed (the rewind cap). CPU thread (stats callback).
  double m_neo_local_per = 0;
  double m_neo_local_load = 0;
  // The last re-run speeds measured (rewinds of 2+ fields): their median is this PC's speed
  // (one window alone is noisy: 7 to 21 ms per field on the same PC in the logs).
  std::vector<std::pair<double, double>> m_neo_speed_samples;  // {ms per field, load ms}
  // Time sync: this PC ran ahead of the others (it waited for their inputs on most fields),
  // so it runs a little slower until it's back in step. CPU thread (stats callback).
  u64 m_neo_prev_stalls = 0;
  int m_neo_calm_windows = 0;
  bool m_neo_slowed = false;
  void NeoSyncSet(bool slow, u64 stalls);
};

}  // namespace Sparking
