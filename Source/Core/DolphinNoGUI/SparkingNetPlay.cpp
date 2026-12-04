// Copyright 2026 Dolphin-Sparking Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinNoGUI/SparkingNetPlay.h"

#include "DolphinNoGUI/SparkingBlob.h"
#include "DolphinNoGUI/SparkingDisplay.h"
#include "DolphinNoGUI/SparkingGecko.h"
#include "DolphinNoGUI/SparkingReplay.h"
#include "DolphinNoGUI/SparkingHud.h"
#include "DolphinNoGUI/SparkingInputDisplay.h"
#include "DolphinNoGUI/SparkingLobby.h"
#include "DolphinNoGUI/SparkingNet.h"
#include "DolphinNoGUI/SparkingWatch.h"

#include <algorithm>
#include <cctype>
#include <array>
#include <charconv>
#include <filesystem>
#include <limits>
#include <set>
#include <string_view>

#include <fmt/format.h>

#include "Common/Crypto/SHA1.h"
#include "Common/FileUtil.h"
#include "Common/IOFile.h"
#include "Common/IniFile.h"
#include "Core/ConfigManager.h"
#include "Common/NandPaths.h"
#include "Common/StringUtil.h"
#include "Common/TraversalClient.h"
#include "Core/Boot/Boot.h"
#include "Core/Config/MainSettings.h"
#include "Core/Config/NetplaySettings.h"
#include "Core/Config/UISettings.h"
#include "Core/Core.h"
#include "Core/IOS/FS/FileSystem.h"
#include "Core/NeoCode.h"
#include "Core/State.h"
#include "Core/System.h"
#include "Core/TitleDatabase.h"
#include "UICommon/GameFile.h"
#include "UICommon/GameFileCache.h"

namespace Sparking
{
namespace
{
std::string_view GameStatusString(NetPlay::SyncIdentifierComparison c)
{
  using C = NetPlay::SyncIdentifierComparison;
  switch (c)
  {
  case C::SameGame:
    return "ok";
  case C::DifferentHash:
    return "wrong_hash";
  case C::DifferentDiscNumber:
    return "wrong_disc";
  case C::DifferentRevision:
    return "wrong_revision";
  case C::DifferentRegion:
    return "wrong_region";
  case C::DifferentGame:
    return "not_found";
  default:
    return "unknown";
  }
}

std::string_view TraversalErrorString(Common::TraversalClient::FailureReason r)
{
  using R = Common::TraversalClient::FailureReason;
  switch (r)
  {
  case R::BadHost:
    return "bad_host";
  case R::VersionTooOld:
    return "version_too_old";
  case R::ServerForgotAboutUs:
    return "server_forgot";
  case R::SocketSendError:
    return "socket_send_error";
  case R::ResendTimeout:
    return "resend_timeout";
  default:
    return "unknown";
  }
}

// Control messages travel as NetPlay chat starting with this marker (ASCII unit separator, which
// nobody types). Version the payload so a future protocol change can't be misread.
constexpr std::string_view CONTROL_MARKER = "\x1fSPK1 ";

// A DRAGON NET username: 3-20 letters, digits, _ . - (what the server allows).
bool IsAccountName(const std::string& s)
{
  if (s.size() < 3 || s.size() > 20)
    return false;
  return std::ranges::all_of(s, [](char c) {
    return std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '.' || c == '-';
  });
}

std::vector<std::string> SplitSpaces(std::string_view s)
{
  std::vector<std::string> out;
  size_t i = 0;
  while (i < s.size())
  {
    const size_t j = s.find(' ', i);
    const size_t end = j == std::string_view::npos ? s.size() : j;
    if (end > i)
      out.emplace_back(s.substr(i, end - i));
    i = end + 1;
  }
  return out;
}

std::optional<AutoMap> ParseAutoMap(std::string_view s)
{
  if (s == "wii" || s == "wiimote")
    return AutoMap::Wiimote;
  if (s == "gc" || s == "gamecube")
    return AutoMap::GameCube;
  if (s == "none" || s == "off")
    return AutoMap::None;
  return std::nullopt;
}
}  // namespace

bool IsSafeStateName(std::string_view name)
{
  if (name.empty() || name.size() > 96 || name.front() == '.')
    return false;
  // .sst is our naming; .sav is what regular Dolphin's "Save State to File" writes. Same format.
  if (name.size() < 5 ||
      (name.substr(name.size() - 4) != ".sst" && name.substr(name.size() - 4) != ".sav"))
    return false;
  for (const char c : name)
  {
    const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                    c == '-' || c == '_' || c == '.';
    if (!ok)
      return false;
  }
  return name.find("..") == std::string_view::npos;
}

std::optional<std::string> HashFile(const std::string& path)
{
  File::IOFile f(path, "rb");
  if (!f.IsOpen())
    return std::nullopt;
  std::vector<u8> data(f.GetSize());
  if (!data.empty() && !f.ReadBytes(data.data(), data.size()))
    return std::nullopt;
  return Common::SHA1::DigestToString(Common::SHA1::CalculateDigest(data));
}

std::string HashWiiSave(u64 title_id)
{
  namespace fs = std::filesystem;
  const fs::path root = StringToPath(
      Common::GetTitleDataPath(title_id, Common::FromWhichRoot::Configured));
  std::error_code ec;
  if (!fs::is_directory(root, ec))
    return "missing";

  std::vector<fs::path> files;
  for (const auto& entry : fs::recursive_directory_iterator(root, ec))
  {
    if (entry.is_regular_file(ec))
      files.push_back(entry.path());
  }
  if (files.empty())
    return "missing";
  std::sort(files.begin(), files.end());

  // Hash relative path + size + contents of every file, in a stable order.
  auto ctx = Common::SHA1::CreateContext();
  for (const fs::path& file : files)
  {
    const std::string rel = PathToString(file.lexically_relative(root).generic_u8string());
    File::IOFile f(PathToString(file), "rb");
    std::vector<u8> data(f.IsOpen() ? f.GetSize() : 0);
    if (!data.empty() && !f.ReadBytes(data.data(), data.size()))
      data.clear();
    ctx->Update(rel);
    ctx->Update(fmt::format(":{}:", data.size()));
    ctx->Update(data);
  }
  return Common::SHA1::DigestToString(ctx->Finish());
}

NetPlaySession::NetPlaySession() = default;

NetPlaySession::~NetPlaySession()
{
  StopAutoTicker();
  *m_alive = false;
  Shutdown();
  SetPresentationLocked(false);
}

bool NetPlaySession::Start(const NetPlayOptions& options)
{
  m_nickname = options.nickname.empty() ? Config::Get(Config::NETPLAY_NICKNAME) : options.nickname;
  m_local_link = options.link.empty() ? DetectLinkType() : options.link;
  m_local_account = IsAccountName(options.account) ? options.account : std::string();
  Emit("link", Json().Add("type", m_local_link));
  SetHudNetplayStats(-2, static_cast<int>(Config::Get(Config::NETPLAY_BUFFER_SIZE)));
  m_mode = IsValidLobbyMode(options.mode) ? options.mode : "any";
  // No F1-F3 switching in netplay battles (Buffer Training is solo: allowed there).
  SetPresentationLocked(m_mode != "training");
  // Buffer Training is a solo session: never listed, nobody else gets in.
  m_public = options.is_public && options.host_game_path.has_value() && m_mode != "training";
  m_region = options.region.empty() ? "NA" : options.region;
  m_public_address = options.public_address;
  m_automap = options.automap;
  m_spectate = options.spectate && !options.host_game_path;
  m_ranked = options.ranked && options.host_game_path.has_value() && m_mode != "training";
  m_ranked_lobby = options.ranked;
  m_koth = (options.koth || m_ranked) && m_mode != "training";
  if (m_ranked)
    m_public = false;  // listed by the ranked server instead
  m_koth_cap = m_mode == "team" ? 1 : 2;  // Team Battle: 1 win takes the set; otherwise first to 2
  m_state_dir = options.state_dir;
  m_port_gecko = options.port_gecko;
  m_gecko_defaults = options.gecko_defaults;

  // Build the candidate list used to match whatever game the host picks. We check the paths the
  // frontend passed explicitly first, then Dolphin's configured game folders.
  {
    std::vector<std::string> paths = options.game_paths;
    if (options.host_game_path)
      paths.insert(paths.begin(), *options.host_game_path);

    const std::vector<std::string> iso_dirs = Config::GetIsoPaths();
    const std::vector<std::string_view> dir_views(iso_dirs.begin(), iso_dirs.end());
    for (std::string& p :
         UICommon::FindAllGamePaths(dir_views, Config::Get(Config::MAIN_RECURSIVE_ISO_PATHS)))
    {
      paths.push_back(std::move(p));
    }

    for (const std::string& path : paths)
    {
      auto game = std::make_shared<const UICommon::GameFile>(path);
      if (game->IsValid())
        m_games.push_back(std::move(game));
    }
  }

  const std::string traversal_choice = Config::Get(Config::NETPLAY_TRAVERSAL_CHOICE);
  const std::string traversal_host = Config::Get(Config::NETPLAY_TRAVERSAL_SERVER);
  const u16 traversal_port = Config::Get(Config::NETPLAY_TRAVERSAL_PORT);
  const u16 traversal_port_alt = Config::Get(Config::NETPLAY_TRAVERSAL_PORT_ALT);

  std::string connect_host;
  u16 connect_port = 0;

  if (options.host_game_path)
  {
    const auto game = m_games.empty() ? nullptr : m_games.front();
    if (!game || game->GetFilePath() != *options.host_game_path)
    {
      Emit("error", Json().Add("code", "invalid_game").Add("path", *options.host_game_path));
      return false;
    }

    m_use_traversal = traversal_choice == "traversal";
    u16 host_port = Config::Get(Config::NETPLAY_HOST_PORT);
    if (m_use_traversal)
      host_port = Config::Get(Config::NETPLAY_LISTEN_PORT);

    m_server = std::make_unique<NetPlay::NetPlayServer>(
        host_port, Config::Get(Config::NETPLAY_USE_UPNP), this,
        NetPlay::NetTraversalConfig{m_use_traversal, traversal_host, traversal_port,
                                    traversal_port_alt});
    if (!m_server->is_connected)
    {
      Emit("error", Json().Add("code", "listen_failed").Add("port", host_port));
      m_server.reset();
      return false;
    }

    const Core::TitleDatabase title_db;
    m_host_game_name = game->GetNetPlayName(title_db);
    m_server->ChangeGame(game->GetSyncIdentifier(), m_host_game_name);

    const std::string network_mode = Config::Get(Config::NETPLAY_NETWORK_MODE);
    m_server->SetHostInputAuthority(network_mode == "hostinputauthority" ||
                                    network_mode == "golf");
    m_server->AdjustPadBufferSize(Config::Get(Config::NETPLAY_BUFFER_SIZE));

    connect_host = "127.0.0.1";
    connect_port = m_server->GetPort();
  }
  else if (options.join_target)
  {
    const std::string& target = *options.join_target;
    const size_t colon = target.rfind(':');
    if (colon != std::string::npos)
    {
      // Direct connection: "1.2.3.4:2626"
      m_use_traversal = false;
      connect_host = target.substr(0, colon);
      // Dolphin builds with -fno-exceptions, so parse without std::stoul.
      const char* first = target.data() + colon + 1;
      const char* last = target.data() + target.size();
      const auto [ptr, ec] = std::from_chars(first, last, connect_port);
      if (ec != std::errc() || ptr != last || connect_port == 0)
      {
        Emit("error", Json().Add("code", "bad_address").Add("target", target));
        return false;
      }
    }
    else
    {
      // Traversal room code
      m_use_traversal = true;
      connect_host = target;
      connect_port = Config::Get(Config::NETPLAY_CONNECT_PORT);
    }
  }
  else
  {
    Emit("error", Json().Add("code", "no_session_target"));
    return false;
  }

  Emit("lobby_opening", Json()
                            .Add("role", m_server ? "host" : "client")
                            .Add("traversal", m_use_traversal)
                            .Add("nickname", m_nickname)
                            .Add("known_games", static_cast<int64_t>(m_games.size())));

  m_client = std::make_unique<NetPlay::NetPlayClient>(
      connect_host, connect_port, this, m_nickname,
      NetPlay::NetTraversalConfig{m_server ? false : m_use_traversal, traversal_host,
                                  traversal_port});

  if (!m_client->IsConnected())
  {
    // OnConnectionError / OnTraversalError has already emitted the specific reason.
    Emit("error", Json().Add("code", "connect_failed"));
    Shutdown();
    return false;
  }

  Emit("lobby_ready", Json().Add("role", m_server ? "host" : "client"));
  m_players_dirty = true;
  return true;
}

void NetPlaySession::Shutdown()
{
  StopAutoTicker();
  *m_alive = false;
  if (m_index)
  {
    m_index->Remove();  // take the lobby off the public list first
    m_index.reset();
    m_index_added = false;
  }
  // Same order as the Qt frontend: client first, then server.
  m_client.reset();
  m_server.reset();
}

void NetPlaySession::Pump()
{
  if (!m_client)
    return;

  EmitRoom();

  // (The mode first: joiners show the lobby options of the mode, then the list that goes with it.)
  if (m_server && m_rebroadcast_mode.exchange(false) && m_mode != "any" && m_mode != "training")
    SendControl("mode " + m_mode);  // (before the save check, whose fingerprint includes them)
  if (m_server && m_rebroadcast_codes.exchange(false))
    BroadcastLobbyCodes();
  if (m_server && m_rebroadcast_state.exchange(false))
    BroadcastBattleState();
  if (m_server && m_rebroadcast_save.exchange(false))
    BroadcastSaveCheck();
  if (m_rejected.exchange(false))
  {
    std::string reason;
    {
      std::lock_guard lk(m_links_mutex);
      reason = m_reject_reason;
    }
    Emit("error", Json().Add("code", reason.empty() ? "lobby_full" : reason));
    m_quit = true;
  }
  if (m_server && !m_kick_at.empty())
  {
    const auto now = std::chrono::steady_clock::now();
    std::map<NetPlay::PlayerId, std::string> present;
    for (const NetPlay::Player* p : m_client->GetPlayers())
      present[p->pid] = p->name;
    for (auto it = m_kick_at.begin(); it != m_kick_at.end();)
    {
      // Already gone (left on their own after the notice), or the number now belongs to someone
      // else: nothing more to do.
      const auto who = present.find(it->first);
      if (who == present.end() || (!it->second.name.empty() && who->second != it->second.name))
      {
        it = m_kick_at.erase(it);
        continue;
      }
      if (now >= it->second.kick_at)
      {
        m_server->KickPlayer(it->first);
        it = m_kick_at.erase(it);
        continue;
      }
      if (now >= it->second.next_notice)
      {
        SendControl(fmt::format("reject {} {}", static_cast<int>(it->first), it->second.reason));
        it->second.next_notice = now + std::chrono::milliseconds(250);
      }
      ++it;
    }
  }
  if (m_server && m_rebroadcast_netcode.exchange(false))
    SendControl(m_neocode ? "netcode neocode" : "netcode delay");
  if (m_server)
  {
    PumpAutoBuffer();
    PumpKoth();
    ApplyModeBattleState();
    UpdatePublicListing();
  }
  if (m_rebroadcast_link.exchange(false))
  {
    {
      std::lock_guard lk(m_links_mutex);
      m_links[m_client->GetLocalPlayerId()] = m_local_link;
      m_roles[m_client->GetLocalPlayerId()] = m_spectate ? "spectator" : "player";
      m_accounts[m_client->GetLocalPlayerId()] = m_local_account;
    }
    SendControl(std::string("role ") + (m_spectate ? "spectator" : "player"));
    SendControl("link " + m_local_link);
    if (!m_local_account.empty())
      SendControl("account " + m_local_account);
    PushHudPlayers();
    m_players_dirty = true;
  }

  const auto now = std::chrono::steady_clock::now();
  // Pings change constantly without an Update() callback, so also refresh once a second.
  if (m_players_dirty.exchange(false) || now - m_last_player_emit > std::chrono::seconds(1))
  {
    ApplyAutoMap();
    EmitPlayers();
    m_last_player_emit = now;
  }
}

void NetPlaySession::EmitPlayers()
{
  const auto players = m_client->GetPlayers();
  const auto& pad_map = m_client->GetPadMapping();
  const auto& gba = m_client->GetGBAConfig();
  const auto& wii_map = m_client->GetWiimoteMapping();

  std::map<NetPlay::PlayerId, LinkQuality> quality;
  for (const NetPlay::Player* p : players)
    quality[p->pid] = QualityOf(p->pid, p->ping);

  {
    std::lock_guard lk(m_links_mutex);
    for (const NetPlay::Player* p : players)
      m_names[p->pid] = p->name;
  }
  std::vector<std::string> list;
  list.reserve(players.size());
  for (const NetPlay::Player* p : players)
  {
    int gc_slot = -1, wii_slot = -1;
    for (int i = 0; i < 4; ++i)
    {
      if (pad_map[i] == p->pid && gc_slot < 0)
        gc_slot = i + 1;
      if (wii_map[i] == p->pid && wii_slot < 0)
        wii_slot = i + 1;
    }
    list.push_back(Json()
                       .Add("pid", static_cast<int>(p->pid))
                       .Add("name", p->name)
                       .Add("ping", p->ping)
                       .Add("status", GameStatusString(p->game_status))
                       .Add("is_host", p->IsHost())
                       .Add("gc_slot", gc_slot)
                       .Add("wii_slot", wii_slot)
                       .Add("mapping", NetPlay::GetPlayerMappingString(p->pid, pad_map, gba, wii_map))
                       .Add("revision", p->revision)
                       .Add("link", LinkOf(p->pid))
                       .Add("account", AccountOf(p->pid))
                       .Add("role", p->IsHost() ? std::string("player") : RoleOf(p->pid))
                       .Add("jitter", quality[p->pid].jitter_ms)
                       .Add("quality", quality[p->pid].rating)
                       .Add("state_status", [&]() -> std::string {
                         if (!m_server)
                           return "";
                         const auto it = m_state_acks.find(p->pid);
                         return it == m_state_acks.end() ? "pending" : it->second;
                       }())
                       .Add("save_status", [&]() -> std::string {
                         if (!m_server)
                           return "";
                         const auto it = m_save_acks.find(p->pid);
                         return it == m_save_acks.end() ? "pending" : it->second;
                       }())
                       .Str());
  }

  Emit("players", Json()
                      .AddRaw("players", JsonArray(list))
                      .Add("all_have_game", m_client->DoAllPlayersHaveGame())
                      .Add("in_game", m_game_running.load()));
}

void NetPlaySession::EmitRoom()
{
  if (!m_server)
    return;

  Json room;
  if (m_use_traversal)
  {
    if (!Common::g_TraversalClient)
      return;
    switch (Common::g_TraversalClient->GetState())
    {
    case Common::TraversalClient::State::Connecting:
      room.Add("type", "traversal").Add("state", "connecting");
      break;
    case Common::TraversalClient::State::Connected:
    {
      const auto host_id = Common::g_TraversalClient->GetHostID();
      room.Add("type", "traversal")
          .Add("state", "ready")
          .Add("code", std::string(host_id.begin(), host_id.end()));
      break;
    }
    case Common::TraversalClient::State::Failure:
      room.Add("type", "traversal").Add("state", "failed");
      break;
    }
  }
  else
  {
    std::vector<std::string> addrs;
    for (const std::string& iface : m_server->GetInterfaceSet())
      addrs.push_back(Json::Escape(m_server->GetInterfaceHost(iface)));
    room.Add("type", "direct")
        .Add("state", "ready")
        .Add("port", static_cast<int>(m_server->GetPort()))
        .AddRaw("addresses", JsonArray(addrs));
  }

  room.Add("public", m_public).Add("mode", m_mode);
  std::string json = room.Str();
  if (json == m_last_room_json)
    return;
  m_last_room_json = std::move(json);
  Emit("room", room);
}

void NetPlaySession::ApplyAutoMap()
{
  if (!m_server || m_automap == AutoMap::None || m_game_running)
    return;

  NetPlay::PadMappingArray map = m_automap == AutoMap::Wiimote ? m_server->GetWiimoteMapping() :
                                                                  m_server->GetPadMapping();
  bool changed = false;
  const auto now = std::chrono::steady_clock::now();
  auto players = m_client->GetPlayers();
  std::ranges::sort(players, {}, &NetPlay::Player::pid);  // first come, first served
  int spectators = 0;
  // Dolphin hands every newcomer a free port as they connect: only ports 1-2 are for playing.
  if (m_automap == AutoMap::GameCube)
  {
    for (size_t i = MAX_PLAYERS; i < map.size(); ++i)
    {
      if (map[i] != 0)
      {
        map[i] = 0;
        changed = true;
      }
    }
  }
  if (m_koth && m_automap == AutoMap::GameCube)
  {
    KothMap(map, changed, players);
  }
  else
  {
    for (const NetPlay::Player* p : players)
    {
      m_first_seen.try_emplace(p->pid, now);
      if (m_kick_at.contains(p->pid))
        continue;
      if (m_mode == "training" && !p->IsHost())
      {
        RejectPlayer(p->pid, "training_solo");
        continue;
      }
      std::string role = p->IsHost() ? "player" : RoleOf(p->pid);
      if (role == "pending")
      {
        // Older builds never say: after a few seconds they count as players.
        if (now - m_first_seen[p->pid] < std::chrono::seconds(3))
          continue;
        role = "player";
      }
      const auto mapped = std::find(map.begin(), map.end(), p->pid);
      if (role == "spectator")
      {
        if (mapped != map.end())  // spectators never hold a port
        {
          *mapped = 0;
          changed = true;
        }
        if (++spectators > MAX_SPECTATORS)
          RejectPlayer(p->pid, "spectators_full");
        continue;
      }
      if (mapped != map.end())
        continue;
      const auto ports = map.begin() + MAX_PLAYERS;  // GameCube ports 1-2 only
      const auto free_slot = std::find(map.begin(), ports, NetPlay::PlayerId{0});
      if (free_slot == ports)
      {
        RejectPlayer(p->pid, "lobby_full");
        continue;
      }
      *free_slot = p->pid;
      changed = true;
    }
  }
  for (auto it = m_first_seen.begin(); it != m_first_seen.end();)
  {
    const bool gone = std::ranges::none_of(players, [&](const NetPlay::Player* p) {
      return p->pid == it->first;
    });
    it = gone ? m_first_seen.erase(it) : std::next(it);
  }

  if (changed)
  {
    if (m_automap == AutoMap::Wiimote)
      m_server->SetWiimoteMapping(map);
    else
      m_server->SetPadMapping(map);
  }

  // Upstream gives every joiner BOTH a GC port and a Wii Remote. Clear the other kind so the game
  // only sees the controller type we chose (e.g. no stray Wii Remotes in GameCube mode).
  const NetPlay::PadMappingArray other = m_automap == AutoMap::Wiimote ?
                                             m_server->GetPadMapping() :
                                             m_server->GetWiimoteMapping();
  if (std::ranges::any_of(other, [](NetPlay::PlayerId pid) { return pid != 0; }))
  {
    const NetPlay::PadMappingArray empty{};
    if (m_automap == AutoMap::Wiimote)
      m_server->SetPadMapping(empty);
    else
      m_server->SetWiimoteMapping(empty);
  }
}

std::string NetPlaySession::AccountOf(NetPlay::PlayerId pid)
{
  std::lock_guard lk(m_links_mutex);
  const auto it = m_accounts.find(pid);
  return it == m_accounts.end() ? std::string() : it->second;
}

std::string NetPlaySession::RoleOf(NetPlay::PlayerId pid)
{
  std::lock_guard lk(m_links_mutex);
  const auto it = m_roles.find(pid);
  return it == m_roles.end() ? std::string("pending") : it->second;
}

void NetPlaySession::RejectPlayer(NetPlay::PlayerId pid, std::string_view reason)
{
  {
    // Player list first, then our lock (Dolphin calls OnPlayerDisconnect holding its own lock).
    const auto players = m_client->GetPlayers();
    std::lock_guard lk(m_links_mutex);
    for (const NetPlay::Player* p : players)
      m_names[p->pid] = p->name;
  }
  // Tell them why (repeated until then: a brand-new joiner may miss the first one), and remove
  // them a moment later.
  const auto now = std::chrono::steady_clock::now();
  std::string name;
  {
    std::lock_guard lk(m_links_mutex);
    if (const auto it = m_names.find(pid); it != m_names.end())
      name = it->second;
  }
  m_kick_at[pid] = PendingKick{std::string(reason), name, now + std::chrono::milliseconds(1500), now};
  Emit("player_rejected", Json().Add("pid", static_cast<int>(pid)).Add("reason", reason));
}

bool NetPlaySession::HandleCommand(const Command& cmd)
{
  if (!m_client)
    return false;

  const auto host_only = [&] {
    if (m_server)
      return true;
    Emit("error", Json().Add("code", "host_only").Add("command", cmd.name));
    return false;
  };

  if (cmd.name == "start")
  {
    if (host_only())
      CmdStart(cmd.arg == "force");
  }
  else if (cmd.name == "chat")
  {
    if (!cmd.arg.empty())
    {
      m_client->SendChatMessage(cmd.arg);
      Emit("chat", Json().Add("from", m_nickname).Add("text", cmd.arg).Add("self", true));
    }
  }
  else if (cmd.name == "stop")
  {
    // The King of the Hill host referees: its Stop ends the set for everyone, pad or not.
    if (m_game_running && m_koth && m_server)
      m_client->RequestStopGameForEveryone();
    else if (m_game_running)
      m_client->RequestStopGame();
  }
  else if (cmd.name == "buffer")
  {
    // "buffer <n>": manual (turns automatic off). "buffer auto": chosen from the pings at the
    // start of the match and again right after each KO.
    if (host_only())
    {
      if (cmd.arg == "auto")
      {
        m_auto_buffer = true;
        Emit("buffer_mode", Json().Add("auto", true));
      }
      else
      {
        const bool was_auto = m_auto_buffer.exchange(false);
        if (was_auto)
          Emit("buffer_mode", Json().Add("auto", false));
        m_server->AdjustPadBufferSize(static_cast<unsigned>(std::max(0, std::atoi(cmd.arg.c_str()))));
      }
    }
  }
  else if (cmd.name == "netcode")
  {
    // The lobby's "Rollback ( W.I.P )" switch (host).
    if (host_only())
    {
      if (m_game_running)
        Emit("error", Json().Add("code", "game_running").Add("command", cmd.name));
      else if (cmd.arg == "neocode" || cmd.arg == "delay")
      {
        m_neocode = cmd.arg == "neocode";
        m_rebroadcast_netcode = true;
        Emit("netcode", Json().Add("mode", cmd.arg));
      }
      else
        Emit("error", Json().Add("code", "bad_argument").Add("command", cmd.name));
    }
  }
  else if (cmd.name == "neo_budget")
  {
    // Host, tests / tuning: the hitch a NEOcode rewind may cost (ms, 10-150; default 34). The
    // automatic minimum buffer follows: a bigger budget = a lower buffer, longer rewinds.
    if (host_only())
    {
      const int ms = std::atoi(cmd.arg.c_str());
      if (ms < 10 || ms > 150)
        Emit("error", Json().Add("code", "bad_argument").Add("command", cmd.name));
      else
      {
        m_neo_budget_ms = ms;
        Emit("neo_budget", Json().Add("ms", ms).Add("rollback_fields", NeoRollbackFields()));
      }
    }
  }
  else if (cmd.name == "codes")
  {
    // Host: the lobby's optional codes ([Sparking.LobbyCodes]) switched on for everyone:
    // "codes Name A|Name B", or "codes" / "codes none" for none.
    if (host_only())
    {
      if (m_game_running)
      {
        Emit("error", Json().Add("code", "game_running").Add("command", cmd.name));
      }
      else
      {
        SetLobbyCodes(cmd.arg == "none" ? std::string{} : cmd.arg);
        m_rebroadcast_codes = true;
        m_rebroadcast_save = true;  // everyone re-checks their setup (it includes these)
      }
    }
  }
  else if (cmd.name == "kick")
  {
    if (host_only())
      m_server->KickPlayer(static_cast<NetPlay::PlayerId>(std::atoi(cmd.arg.c_str())));
  }
  else if (cmd.name == "automap")
  {
    if (host_only())
    {
      if (const auto mode = ParseAutoMap(cmd.arg))
      {
        m_automap = *mode;
        m_players_dirty = true;
      }
      else
      {
        Emit("error", Json().Add("code", "bad_argument").Add("command", cmd.name));
      }
    }
  }
  else if (cmd.name == "save_check")
  {
    if (host_only())
      BroadcastSaveCheck();
  }
  else if (cmd.name == "battle_state")
  {
    if (host_only())
      CmdBattleState(cmd.arg);
  }
  else if (cmd.name == "mode")
  {
    // Host: switch a Player Match lobby's mode between matches ("mode single" / "mode team").
    // Battle Lounge and ranked lobbies keep the mode they opened with (their sets and ladders
    // depend on it); never in Buffer Training.
    if (host_only())
    {
      if (cmd.arg != "single" && cmd.arg != "team")
        Emit("error", Json().Add("code", "bad_argument").Add("command", cmd.name));
      else if (m_mode == "training" || m_koth || m_ranked)
        Emit("error", Json().Add("code", "not_allowed").Add("command", cmd.name));
      else if (m_game_running)
        Emit("error", Json().Add("code", "game_running").Add("command", cmd.name));
      else
        SetMode(cmd.arg);
    }
  }
  else if (cmd.name == "players")
  {
    EmitPlayers();
  }
  else if (cmd.name == "step_down")
  {
    // Battle Lounge: go to the back of the line (forfeiting the set if this player is fighting).
    // (A joiner by address learns it's a Battle Lounge from the host's "koth" messages.)
    if ((!m_koth && m_seen_koth_cap == 0) || m_ranked)
      Emit("error", Json().Add("code", "not_allowed").Add("command", cmd.name));
    else if (m_server)
    {
      std::lock_guard lk(m_step_down_mutex);
      m_step_down.push_back(m_client->GetLocalPlayerId());
    }
    else
      SendControl("kothstepdown");
  }
  else if (cmd.name == "ask_start")
  {
    // Ranked host: ask the other player to approve the start ("start_answered" comes back).
    if (host_only())
    {
      m_asked_start = true;
      SendControl("askstart");
    }
  }
  else if (cmd.name == "answer_start")
  {
    if (cmd.arg != "yes" && cmd.arg != "no")
      Emit("error", Json().Add("code", "bad_argument").Add("command", cmd.name));
    else if (!m_server)
      SendControl("startanswer " + cmd.arg);
  }
  else if (cmd.name == "quit" || cmd.name == "eof")
  {
    if (m_game_running)
      m_client->RequestStopGame();
    m_quit = true;
  }
  else
  {
    return false;
  }
  return true;
}

void NetPlaySession::CmdStart(bool force)
{
  if (m_game_running)
    return;

  if (m_koth)
  {
    ApplyAutoMap();  // pads 1-2 = the first two in line
    if (m_line.size() < 2)
    {
      Emit("error", Json().Add("code", "koth_need_two"));
      return;
    }
  }

  if (!force && !m_client->DoAllPlayersHaveGame())
  {
    Emit("error", Json().Add("code", "not_all_players_have_game"));
    return;
  }

  {
    std::lock_guard lk(m_game_mutex);
    if (!m_has_current_game || !FindGameFile(m_current_game))
    {
      Emit("error", Json().Add("code", "game_not_found"));
      return;
    }
  }

  bool has_battle_state;
  {
    std::lock_guard lk(m_game_mutex);
    has_battle_state = m_battle_state.has_value();
  }
  if (!force && !IsSaveDataReady())
  {
    Emit("error", Json().Add("code", "save_data_mismatch"));
    return;
  }

  if (!force && has_battle_state && !IsBattleStateReady())
  {
    Emit("error", Json().Add("code", "battle_state_not_ready"));
    return;
  }

  if (m_auto_buffer)
    ApplyAutoBuffer("match_start");
  m_seen_results = HudResultCount();
  m_auto_due.reset();
  if (m_koth)
  {
    m_koth_paused = false;
    m_next_set_at.reset();
    m_set_players = {m_line[0], m_line[1]};
    m_set_base = {HudPortWins(1), HudPortWins(2)};
    m_set_wins = {};
    for (auto& slot : m_ko_reports)
      for (auto& v : slot)
        v = 0;
    m_set_decided = false;
    m_set_winner_port = 0;
    m_set_stop_at.reset();
    m_set_live = true;
  }
  if (!m_server->RequestStartGame())
  {
    m_set_live = false;
    Emit("error", Json().Add("code", "start_rejected"));
  }
  BroadcastKoth(true);
}

std::optional<NetPlaySession::AutoBufferChoice> NetPlaySession::AutoBufferTarget()
{
  // Worst player: its typical ping (the median of its last ~10, so one spike doesn't count),
  // divided by 12 and rounded up: one buffer step per 12 ms (BT3 reads the pads 120 times a
  // second over a 60 Hz netplay: ~8 ms a step, plus the round trip).
  std::map<NetPlay::PlayerId, std::vector<u32>> all;
  {
    std::lock_guard lk(m_quality_mutex);
    all = m_ping_samples;
  }
  // Only the players: a spectator's ping doesn't delay anyone's inputs (it sends none).
  std::set<NetPlay::PlayerId> playing;
  if (m_client)
  {
    for (const NetPlay::PlayerId pid : m_client->GetPadMapping())
    {
      if (pid > 0)
        playing.insert(pid);
    }
  }
  // This instance's own entry is ~0 ms (it's the host): it says nothing about the wait for the
  // others' inputs. Without a measured opponent there's nothing to go on: keep the buffer.
  const NetPlay::PlayerId self = m_client ? m_client->GetLocalPlayerId() : 0;
  // Battle Lounge with the host not playing: the two players' inputs go through the host, so
  // each waits for the other's ping AND its own (the two highest add up).
  const bool relayed = m_client && playing.size() >= 2 && !playing.contains(self);
  std::vector<std::pair<u32, int>> relay;  // {high, jitter} of each player, for `relayed`
  std::optional<AutoBufferChoice> worst;
  for (auto& [pid, samples] : all)
  {
    if (samples.size() < 3 || pid == self || (!playing.empty() && !playing.contains(pid)))
      continue;
    const int jitter = QualityOf(pid, samples.back()).jitter_ms;
    std::ranges::sort(samples);
    const u32 typical = samples[samples.size() / 2];
    int buffer = std::clamp(static_cast<int>((typical + 11) / 12), 1, 20);
    // (NEOcode, below: its own, from the high ping)
    const size_t at = std::min(samples.size() - 1, (samples.size() * 9 + 9) / 10 - 1);
    const u32 high = samples[at];
    // NEOcode: BT3 reads the pads 120 times a second, so a buffer step is ~8 ms; (ping + jitter)
    // / 8 steps would leave nothing to guess (measured at 50 ms: buffer 6, a rewind every few
    // seconds; buffer 2, 8-19 rewinds a second while mashing). The minimum buffer: that, minus
    // what rewinds may cover, R fields (2 steps each), R being what the slowest player's PC can
    // re-run within the hitch budget (NeoRollbackFields). Never under NEO_MIN_BUFFER.
    if (relayed)
    {
      relay.emplace_back(m_neocode ? high : typical, std::max(jitter, 0));
      continue;
    }
    int rollback_fields = 0;
    double ms_per_field = 0;
    if (m_neocode)
    {
      constexpr int NEO_MIN_BUFFER = 3;
      rollback_fields = NeoRollbackFields(&ms_per_field);
      const int full = static_cast<int>((high + std::max(jitter, 0) + 7) / 8);
      buffer = std::clamp(full - 2 * rollback_fields, NEO_MIN_BUFFER, 20);
    }
    if (!worst || buffer > worst->buffer)
      worst = AutoBufferChoice{buffer, m_neocode ? high : typical, std::max(jitter, 0),
                               rollback_fields, ms_per_field};
  }
  if (relayed && relay.size() >= 2)
  {
    std::ranges::sort(relay, std::greater<>());
    const u32 ping = relay[0].first + relay[1].first;
    const int jitter = relay[0].second + relay[1].second;
    int rollback_fields = 0;
    double ms_per_field = 0;
    int buffer = std::clamp(static_cast<int>((ping + 11) / 12), 1, 20);
    if (m_neocode)
    {
      rollback_fields = NeoRollbackFields(&ms_per_field);
      buffer = std::clamp(static_cast<int>((ping + jitter + 7) / 8) - 2 * rollback_fields, 3, 20);
    }
    worst = AutoBufferChoice{buffer, ping, jitter, rollback_fields, ms_per_field};
  }
  return worst;
}

// NEOcode: smoothed per PC (a single slow rewind doesn't decide alone).
void NetPlaySession::NoteNeoSpeed(NetPlay::PlayerId pid, double ms_per_field, double load_ms)
{
  if (ms_per_field <= 0 || ms_per_field > 500)
    return;
  std::lock_guard lk(m_neo_mutex);
  NeoSpeed& sp = m_neo_speeds[pid];
  sp.ms_per_field = sp.ms_per_field > 0 ? sp.ms_per_field * 0.7 + ms_per_field * 0.3 : ms_per_field;
  if (load_ms > 0)
    sp.load_ms = sp.load_ms > 0 ? sp.load_ms * 0.7 + load_ms * 0.3 : load_ms;
}

// How many fields a rewind may re-run within the hitch budget on the slowest player's PC (1-6;
// before anyone has measured: 10 ms a field, 3 ms a load, the test PC's numbers).
int NetPlaySession::NeoRollbackFields(double* ms_per_field)
{
  double per = 10.0, load = 3.0;
  {
    std::lock_guard lk(m_neo_mutex);
    bool any = false;
    for (const auto& [pid, sp] : m_neo_speeds)
    {
      if (sp.ms_per_field <= 0)
        continue;
      per = any ? std::max(per, sp.ms_per_field) : sp.ms_per_field;
      load = any ? std::max(load, sp.load_ms) : std::max(sp.load_ms, 1.0);
      any = true;
    }
  }
  if (ms_per_field)
    *ms_per_field = per;
  return std::clamp(static_cast<int>((m_neo_budget_ms - load) / per), 1, 6);
}

void NetPlaySession::ApplyAutoBuffer(std::string_view reason)
{
  if (!m_server)
    return;
  const auto choice = AutoBufferTarget();
  if (!choice)
  {
    Emit("buffer_auto", Json().Add("reason", reason).Add("skipped", "measuring"));
    return;
  }
  const int from = m_buffer;
  if (choice->buffer == from && reason != "match_start")
    return;
  Json event = Json()
                   .Add("reason", reason)
                   .Add("from", from)
                   .Add("to", choice->buffer)
                   .Add("ping", static_cast<int>(choice->ping))
                   .Add("jitter", choice->jitter);
  if (m_neocode)
  {
    event.Add("rollback_fields", choice->rollback_fields)
        .AddRaw("ms_per_field", fmt::format("{:.2f}", choice->ms_per_field));
  }
  Emit("buffer_auto", event);
  if (choice->buffer != from)
    m_server->AdjustPadBufferSize(static_cast<unsigned>(choice->buffer));
}

void NetPlaySession::StartAutoTicker()
{
  StopAutoTicker();
  m_ticking = true;
  m_auto_ticker = std::thread([this, alive = m_alive] {
    while (m_ticking)
    {
      std::this_thread::sleep_for(std::chrono::milliseconds(250));
      if (m_ticking)
      {
        Core::QueueHostJob([this, alive](Core::System&) {
          if (!*alive)
            return;
          PumpAutoBuffer();
          PumpKoth();
          // The lobby loop (and its once-a-second player list) doesn't run during a match: the
          // players' ping / jitter for the launcher (rollback match logs).
          const auto now = std::chrono::steady_clock::now();
          if (m_game_running && m_client && now - m_last_player_emit > std::chrono::seconds(1))
          {
            EmitPlayers();
            m_last_player_emit = now;
          }
        });
      }
    }
  });
}

void NetPlaySession::StopAutoTicker()
{
  m_ticking = false;
  if (m_auto_ticker.joinable())
    m_auto_ticker.join();
}

void NetPlaySession::PumpAutoBuffer()
{
  if (!m_server || !m_game_running)
    return;
  const auto now = std::chrono::steady_clock::now();
  // NEOcode: what the minimum buffer is made of, every 5 s (the rollback match log;
  // with a fixed buffer too).
  if (m_neocode && now >= m_neo_report_next)
  {
    m_neo_report_next = now + std::chrono::seconds(5);
    std::vector<std::string> players;
    {
      std::lock_guard lk(m_neo_mutex);
      for (const auto& [pid, sp] : m_neo_speeds)
      {
        players.push_back(Json()
                              .Add("pid", static_cast<int>(pid))
                              .AddRaw("ms_per_field", fmt::format("{:.2f}", sp.ms_per_field))
                              .AddRaw("load_ms", fmt::format("{:.2f}", sp.load_ms))
                              .Str());
      }
    }
    double per = 0;
    const int r = NeoRollbackFields(&per);
    Emit("neocode_speed", Json()
                              .AddRaw("players", JsonArray(players))
                              .Add("rollback_fields", r)
                              .Add("budget_ms", m_neo_budget_ms.load())
                              .AddRaw("ms_per_field", fmt::format("{:.2f}", per)));
  }
  if (!m_auto_buffer)
    return;
  const int results = HudResultCount();
  if (results != m_seen_results)
  {
    // A KO was just counted: decide a moment later (the KO animation is playing), and only
    // within the next 20 s, before the next round starts.
    m_seen_results = results;
    m_auto_due = now + std::chrono::seconds(1);
    m_auto_deadline = now + std::chrono::seconds(20);
  }
  if (m_auto_due && now >= *m_auto_due)
  {
    const bool too_late = HudRoundLive() || now > *m_auto_deadline;
    m_auto_due.reset();
    if (!too_late)
    {
      ApplyAutoBuffer("between_rounds");
      m_live_target.reset();
      return;
    }
  }
  // During the fight too: once a second, and changed when the new value has held for 3 s (a
  // single spike never moves it); NEOcode: 5 s (its rewinds depend on the delay).
  if (now < m_live_next)
    return;
  m_live_next = now + std::chrono::seconds(1);
  const auto choice = AutoBufferTarget();
  if (!choice || choice->buffer == m_buffer)
  {
    m_live_target.reset();
    return;
  }
  if (!m_live_target || m_live_target->first != choice->buffer)
  {
    m_live_target = std::make_pair(choice->buffer, now);
    return;
  }
  if (now - m_live_target->second >= std::chrono::seconds(m_neocode ? 5 : 3))
  {
    m_live_target.reset();
    ApplyAutoBuffer("live");
  }
}

std::unique_ptr<BootParameters> NetPlaySession::TakePendingBoot()
{
  return std::move(m_pending_boot);
}

void NetPlaySession::OnGameEnded()
{
  // Mirrors NetPlayDialog: if the game ended locally (window closed etc.) rather than because
  // the server told us to stop, tell everyone else to stop too.
  if (m_client && !m_got_stop_request)
  {
    if (m_koth && m_server)
      m_client->RequestStopGameForEveryone();  // the host may be waiting in line (no pad)
    else
      m_client->RequestStopGame();
  }

  m_game_running = false;
  StopAutoTicker();
  if (m_neo_slowed)
    NeoSyncSet(false, 0);
  m_got_stop_request = false;
  if (m_neocode_running)
  {
    // No more rewinds: what's still held happened.
    SetEmitGate({});
    ReleaseHeld(std::numeric_limits<u64>::max());
    SetHudNeoR(-1);
    m_neocode_running = false;
    Emit("neocode", Json().Add("state", "off"));
  }
  if (m_koth && m_server)
    OnSetEnded();
  if (m_index && m_index_added)
    m_index->SetInGame(false);
  m_players_dirty = true;
  Emit("game_stopped");
}

// ---------------------------------------------------------------------------------------------
// NetPlay::NetPlayUI. These are called from the netplay thread unless noted otherwise.

// Host thread (called from within NetPlayClient::StartGame, which we invoke on the host thread).
void NetPlaySession::BootGame(const std::string& filename,
                              std::unique_ptr<BootSessionData> boot_session_data)
{
  if (m_index && m_index_added)
    m_index->SetInGame(true);
  m_got_stop_request = false;
  m_game_running = true;
  m_neo_prev_stalls = 0;
  m_neo_calm_windows = 0;
  m_neo_slowed = false;
  StartAutoTicker();   // (joiners too: the player list during the match)
  m_pending_boot = BootParameters::GenerateFromFile(
      filename, boot_session_data ? std::move(*boot_session_data) : BootSessionData());

  std::string state_name;
  {
    std::lock_guard lk(m_game_mutex);
    if (m_battle_state && m_battle_state_local_ok && m_pending_boot)
    {
      state_name = m_battle_state->name;
      m_pending_boot->boot_session_data.SetSavestateData(StatePath(state_name),
                                                         DeleteSavestateAfterBoot::No);
      // Every peer verified the same bytes, so this one load cannot desync the session.
      State::AllowNextNetPlayBootLoad();
    }
  }
  // Memory-watch events name players by their netplay username ("Goku_defeated").
  {
    std::array<std::string, 4> names;
    const auto& pad_map = m_client->GetPadMapping();
    for (const NetPlay::Player* p : m_client->GetPlayers())
    {
      for (int i = 0; i < 4; ++i)
      {
        if (pad_map[i] == p->pid)
          names[i] = p->name;
      }
    }
    SetPortNames(names);
  }
  // Gecko: all codes off except the ones assigned to the GameCube port this player landed on.
  {
    int port = 0;
    const auto& pad_map = m_client->GetPadMapping();
    for (int i = 0; i < 4 && port == 0; ++i)
    {
      if (pad_map[i] == m_client->GetLocalPlayerId())
        port = i + 1;
    }
    SetHudLocalPort(port);  // "YOU WIN"/"YOU LOSE" from this player's side (0 = spectator)
    // Battle Lounge players tell the host each KO they count (it decides the set from those).
    m_local_ko_base = {HudPortWins(1), HudPortWins(2)};
    // (A joiner by address learns it's a Battle Lounge from the host's "koth" messages.)
    if ((m_koth || m_seen_koth_cap > 0) && (port == 1 || port == 2))
    {
      SetHudKoCallback([this, alive = m_alive](int) {
        if (!*alive || !m_client)
          return;
        SendControl(fmt::format("kothko {} {}", HudPortWins(1) - m_local_ko_base[0],
                                HudPortWins(2) - m_local_ko_base[1]));
      });
    }
    else
    {
      SetHudKoCallback({});
    }
    {
      // The other port's input history: only when nobody else plays it (Buffer Training).
      const int other = port == 1 ? 2 : port == 2 ? 1 : 0;
      SetInputDisplayOtherAllowed(other != 0 && (pad_map[other - 1] == 0 ||
                                                 pad_map[other - 1] == m_client->GetLocalPlayerId()));
    }
    PushHudPlayers();       // wired/Wi-Fi icons for whoever is on ports 1/2 this match
    std::shared_ptr<const UICommon::GameFile> game;
    {
      std::lock_guard lk(m_game_mutex);
      game = FindGameFile(m_current_game);
    }
    // Everyone: the game's default-on codes (never any per-port code). This player: + its port's.
    std::vector<std::string> all_port_names;
    for (const auto& [p, n] : m_port_gecko)
      all_port_names.insert(all_port_names.end(), n.begin(), n.end());
    std::vector<std::string> names;
    if (game)
    {
      const std::vector<std::string> lobby = LobbyCodeNames(game->GetGameID(), game->GetRevision());
      all_port_names.insert(all_port_names.end(), lobby.begin(), lobby.end());
    }
    if (game && m_gecko_defaults)
      names = DefaultEnabledGeckoNames(game->GetGameID(), game->GetRevision(), all_port_names);
    // Everyone: the lobby's optional codes the host switched on.
    if (game)
    {
      for (std::string& n : LobbyCodesFor(*game))
        names.push_back(std::move(n));
    }
    // Without a pad (watchers, the Battle Lounge line): pad 1's codes, so this game runs exactly
    // like that player's. (With neither splitscreen remover the game draws both views, which
    // changes its timing: it drifted away from the players' game, KOs went unseen.)
    const int code_port = port == 0 ? 1 : port;
    if (const auto it = m_port_gecko.find(code_port); it != m_port_gecko.end())
      names.insert(names.end(), it->second.begin(), it->second.end());
    std::vector<std::string> missing;
    if (game)
      missing = ActivateExclusiveGeckoCodes(game->GetGameID(), game->GetRevision(), names);
    ApplyAspectForBoot();  // output stretch only, per player
    std::vector<std::string> active, miss;
    m_active_gecko.clear();
    for (const auto& n : names)
    {
      if (std::ranges::find(missing, n) == missing.end())
      {
        active.push_back(Json::Escape(n));
        m_active_gecko.push_back(n);
      }
    }
    for (const auto& n : missing)
      miss.push_back(Json::Escape(n));
    SetHudWideHud(std::ranges::any_of(m_active_gecko, [](const std::string& n) {
      return n.starts_with("Widescreen HUD");
    }));
    Emit("gecko_active", Json()
                             .Add("port", port)
                             .AddRaw("codes", JsonArray(active))
                             .AddRaw("missing", JsonArray(miss)));
  }
  // Replays (--record-replays, or the record_replays command): this game may be recorded from
  // its first round. Ranked and Battle Lounge keep it once the set is decided; Player Match (no
  // sets) keeps it when the game stops. Never Buffer Training.
  if (ReplaysEnabled() && !m_neocode && m_mode != "training")  // (NEOcode: it records guessed inputs)
  {
    ReplayMatch match;
    std::shared_ptr<const UICommon::GameFile> game;
    {
      std::lock_guard lk(m_game_mutex);
      game = FindGameFile(m_current_game);
    }
    if (game)
    {
      match.game_id = game->GetGameID();
      match.revision = game->GetRevision();
    }
    {
      std::lock_guard lk(m_mode_mutex);
      match.mode = m_mode;
      if (match.mode == "any" && !m_seen_mode.empty())  // joiner: the host's mode
        match.mode = m_seen_mode;
    }
    if (match.mode == "any" && m_seen_koth_cap > 0)  // (a host from before "mode" messages)
      match.mode = m_seen_koth_cap == 1 ? "team" : "single";
    const auto& pad_map = m_client->GetPadMapping();
    for (const NetPlay::Player* p : m_client->GetPlayers())
    {
      for (int i = 0; i < 2; ++i)
      {
        if (pad_map[i] == p->pid)
          match.players[i] = p->name;
      }
      if (p->pid == m_client->GetLocalPlayerId())
      {
        for (int i = 0; i < 2; ++i)
        {
          if (pad_map[i] == p->pid)
            match.local_port = i + 1;
        }
      }
    }
    match.gecko = m_active_gecko;
    match.kind = m_ranked_lobby ? "ranked" : (m_koth || m_seen_koth_cap > 0) ? "battle_lounge" : "player_match";
    match.keep_undecided = match.kind == "player_match";
    ReplayArm(match);
  }

  Emit("game_booting", Json().Add("path", filename).Add("battle_state", state_name));
}

void NetPlaySession::StopGame()
{
  if (m_got_stop_request.exchange(true))
    return;
  if (m_stop_game_callback)
    m_stop_game_callback();
}

bool NetPlaySession::IsHosting() const
{
  return m_server != nullptr;
}

void NetPlaySession::Update()
{
  m_players_dirty = true;
  // Netplay thread, right after a ping update: same thread that writes the player list.
  if (!m_client)
    return;
  // Netplay thread, right after a ping update: same thread that writes the player list.
  u32 ping = 0;  // the same figure Dolphin shows as "Ping": the highest player ping
  NetPlay::PlayerId worst = 0;
  const auto now = std::chrono::steady_clock::now();
  const auto players = m_client->GetPlayers();
  {
    std::lock_guard lk(m_quality_mutex);
    const bool sample = now - m_last_ping_sample >= std::chrono::milliseconds(900);
    if (sample)
      m_last_ping_sample = now;
    for (const NetPlay::Player* p : players)
    {
      if (sample)
      {
        auto& samples = m_ping_samples[p->pid];
        samples.push_back(p->ping);
        if (samples.size() > 10)  // ~10 seconds of history
          samples.erase(samples.begin());
      }
      if (p->ping >= ping)
      {
        ping = p->ping;
        worst = p->pid;
      }
    }
  }
  const LinkQuality q = QualityOf(worst, ping);
  SetHudNetplayStats(static_cast<int>(ping), -2);
  SetHudLinkQuality(q.jitter_ms, q.rating);
}

void NetPlaySession::AppendChat(const std::string& msg)
{
  // NetPlayClient formats remote chat as "name[pid]: text".
  const size_t marker = msg.find(CONTROL_MARKER);
  if (marker != std::string::npos)
  {
    const std::string prefix = msg.substr(0, marker);
    const size_t open = prefix.rfind('[');
    const size_t close = prefix.rfind(']');
    if (open != std::string::npos && close != std::string::npos && close > open + 1)
    {
      const int pid = std::atoi(prefix.substr(open + 1, close - open - 1).c_str());
      std::string body = msg.substr(marker + CONTROL_MARKER.size());
      Core::QueueHostJob(
          [this, pid, body = std::move(body)](Core::System&) {
            HandleControlMessage(static_cast<NetPlay::PlayerId>(pid), body);
          },
          /*run_during_stop=*/true);
    }
    return;  // never show control traffic as chat
  }
  Emit("chat", Json().Add("text", msg).Add("self", false));
}

void NetPlaySession::OnMsgChangeGame(const NetPlay::SyncIdentifier& sync_identifier,
                                     const std::string& netplay_name)
{
  {
    std::lock_guard lk(m_game_mutex);
    m_current_game = sync_identifier;
    m_current_game_name = netplay_name;
    m_has_current_game = true;
  }
  NetPlay::SyncIdentifierComparison found;
  FindGameFile(sync_identifier, &found);
  m_rebroadcast_save = true;  // saves are per game
  EmitLobbyCodes();           // ...and so are the optional codes
  Emit("game_changed", Json()
                           .Add("name", netplay_name)
                           .Add("game_id", sync_identifier.game_id)
                           .Add("local_status", GameStatusString(found)));
}

void NetPlaySession::OnMsgChangeGBARom(int, const NetPlay::GBAConfig&)
{
}

void NetPlaySession::OnMsgStartGame()
{
  Emit("game_starting");
  // NetPlayClient::StartGame must run on the host ("GUI") thread, like in NetPlayDialog.
  Core::QueueHostJob(
      [this](Core::System&) {
        if (!m_client)
          return;
        std::shared_ptr<const UICommon::GameFile> game;
        {
          std::lock_guard lk(m_game_mutex);
          game = FindGameFile(m_current_game);
        }
        if (game)
        {
          // NEOcode: the players' inputs are guessed ahead (a spectator just plays them). Its sync
          // checksum skips what the per-port codes write (different on every player).
          NeoCode::SetChecksumSkip(
              PortCodeWrites(game->GetGameID(), game->GetRevision(), m_port_gecko));
          m_client->SetNeoCode(m_neocode && !m_spectate, MakeNeoCodeCallbacks());
          {
            std::lock_guard lk(m_sums_mutex);
            m_own_sums.clear();
            m_peer_sums.clear();
            m_own_blocks.clear();
            m_peer_blocks.clear();
            m_blocks_sent = false;
          }
          m_client->StartGame(game->GetFilePath());
          m_neocode_running = m_client->IsNeoCodeActive();
          // Rollback is on for the players, but this one doesn't play (a Battle Lounge host
          // waiting in line, a spectator): it just plays their confirmed inputs.
          if (m_neocode && !m_neocode_running)
            Emit("neocode", Json().Add("state", "watching"));
          if (m_neocode_running)
          {
            SetEmitGate([this](std::string line, std::function<void()> on_final) {
              std::lock_guard lk(m_held_mutex);
              m_held.push_back({NeoCode::NowTicks(), std::move(line), std::move(on_final)});
            });
            Emit("neocode", Json().Add("state", "on"));
          }
        }
        else
        {
          Emit("error", Json().Add("code", "game_not_found"));
        }
      },
      /*run_during_stop=*/true);
}

NeoCode::Callbacks NetPlaySession::MakeNeoCodeCallbacks()
{
  // All called on the CPU thread.
  NeoCode::Callbacks cb;
  cb.save_side = [] {
    BlobWriter blob;
    blob.Put(SaveWatchState());
    blob.Put(SaveHudState());
    return blob.Take();
  };
  cb.load_side = [](const std::string& state) {
    BlobReader blob(state);
    std::string watch, hud;
    blob.Get(watch);
    blob.Get(hud);
    if (blob.Ok())
    {
      LoadWatchState(watch);
      LoadHudState(hud);
    }
  };
  cb.final_until = [this](u64 ticks) { ReleaseHeld(ticks); };
  cb.rewound_to = [this](u64 ticks) {
    std::lock_guard lk(m_held_mutex);
    std::erase_if(m_held, [ticks](const HeldEvent& e) { return e.ticks > ticks; });
  };
  cb.checksum = [this](u64 field, u64 checksum, const std::vector<u64>& blocks) {
    SendControl(fmt::format("neosum {} {:x}", field, checksum));
    std::lock_guard lk(m_sums_mutex);
    m_own_sums[field] = checksum;
    m_own_blocks[field] = blocks;
    while (m_own_blocks.size() > 16)
      m_own_blocks.erase(m_own_blocks.begin());
    CompareSums();
  };
  cb.stats = [this](const NeoCode::Stats& stats) {
    // This PC's re-run speed (the longest re-run over the biggest rewind), for the host's
    // automatic minimum buffer: its own, and sent to it.
    // Only rewinds of 2+ fields: a 1-field re-run is mostly fixed costs, not the speed.
    if (stats.rollback_fields >= 2 && stats.resim_ms > 0 && m_client)
    {
      m_neo_speed_samples.emplace_back(stats.resim_ms / stats.rollback_fields, stats.load_ms);
      if (m_neo_speed_samples.size() > 7)
        m_neo_speed_samples.erase(m_neo_speed_samples.begin());
      std::vector<double> pers, loads;
      for (const auto& [p, l] : m_neo_speed_samples)
      {
        pers.push_back(p);
        if (l > 0)
          loads.push_back(l);
      }
      const auto median = [](std::vector<double> v) {
        if (v.empty())
          return 0.0;
        std::ranges::nth_element(v, v.begin() + v.size() / 2);
        return v[v.size() / 2];
      };
      m_neo_local_per = median(pers);
      if (!loads.empty())
        m_neo_local_load = median(loads);
      // The rewind cap: as many fields as this PC re-runs (plus the load) within
      // NEO_MAX_FREEZE_MS; a later input makes the game wait for it instead. Logs: rewinds of
      // 5-7 fields froze 100-380 ms on a PC re-running a field in 15-33 ms.
      constexpr double NEO_MAX_FREEZE_MS = 90;
      NeoCode::SetMaxRewind(std::max(
          3, static_cast<int>((NEO_MAX_FREEZE_MS - m_neo_local_load) / m_neo_local_per)));
      if (m_server)
        NoteNeoSpeed(m_client->GetLocalPlayerId(), m_neo_local_per, m_neo_local_load);
      else
        SendControl(fmt::format("neospeed {:.2f} {:.2f}", m_neo_local_per, m_neo_local_load));
    }
    // Time sync. Waiting on most fields of a window (60 fields, ~1 s) while guessing is
    // allowed means this PC is ahead of the others (or they can't keep full speed): run 1.5%
    // slower until the waits stop (two calm windows), instead of stalling every field
    // (a log: 22 s of a stall on each of 60 fields a second, rollback unused).
    // (Not in the first 5 s: the match start always waits a few dozen times.)
    if (stats.stalls >= m_neo_prev_stalls && stats.field >= 300)
    {
      const u64 stalled = stats.stalls - m_neo_prev_stalls;
      if (!m_neo_slowed && stalled >= 15)
      {
        NeoSyncSet(true, stalled);
      }
      else if (m_neo_slowed)
      {
        m_neo_calm_windows = stalled <= 2 ? m_neo_calm_windows + 1 : 0;
        if (m_neo_calm_windows >= 2)
          NeoSyncSet(false, stalled);
      }
    }
    m_neo_prev_stalls = stats.stalls;
    // R: game frames (2 fields) of the biggest re-run since the last stats.
    const int r = (stats.rollback_fields + 1) / 2;
    SetHudNeoR(r);
    Emit("neocode", Json()
                        .Add("state", stats.guessing ? "on" : "waiting")
                        .Add("r", r)
                        .Add("field", static_cast<int64_t>(stats.field))
                        .Add("rollbacks", static_cast<int64_t>(stats.rollbacks))
                        .Add("rollback_fields", static_cast<int64_t>(stats.rollback_fields_total))
                        .Add("stalls", static_cast<int64_t>(stats.stalls))
                        .Add("polls", static_cast<int64_t>(stats.polls))
                        .Add("guesses", static_cast<int64_t>(stats.guesses))
                        .Add("wrong_guesses", static_cast<int64_t>(stats.wrong_guesses))
                        .Add("queued", static_cast<int64_t>(stats.queued))
                        .Add("saves_skipped", static_cast<int64_t>(stats.saves_skipped))
                        .Add("max_rewind", stats.max_rewind)
                        .AddRaw("save_ms", fmt::format("{:.2f}", stats.save_ms))
                        .AddRaw("load_ms", fmt::format("{:.2f}", stats.load_ms))
                        .AddRaw("resim_ms", fmt::format("{:.2f}", stats.resim_ms)));
  };
  cb.failed = [](const std::string& reason) {
    SetHudNeoR(-1);
    Emit("neocode", Json().Add("state", "failed").Add("reason", reason));
  };
  return cb;
}

// Time sync: this PC at 98.5% speed (slow) or back to normal. Any thread: the speed is set on
// the host thread (CoreTiming reads it there), and only when nothing else changed it.
static constexpr float NEO_SYNC_SLOW = 0.985f;

void NetPlaySession::NeoSyncSet(bool slow, u64 stalls)
{
  m_neo_slowed = slow;
  m_neo_calm_windows = 0;
  Core::QueueHostJob([slow](Core::System&) {
    const float now = Config::Get(Config::MAIN_EMULATION_SPEED);
    if (slow && now == 1.0f)
      Config::SetCurrent(Config::MAIN_EMULATION_SPEED, NEO_SYNC_SLOW);
    else if (!slow && now == NEO_SYNC_SLOW)
      Config::SetCurrent(Config::MAIN_EMULATION_SPEED, 1.0f);
  });
  Emit("neocode_sync", Json().Add("slow", slow).Add("stalls", static_cast<int64_t>(stalls)));
}

void NetPlaySession::ReleaseHeld(u64 until_ticks)
{
  std::vector<HeldEvent> ready;
  {
    std::lock_guard lk(m_held_mutex);
    auto it = m_held.begin();
    while (it != m_held.end() && it->ticks <= until_ticks)
      ++it;
    ready.assign(std::make_move_iterator(m_held.begin()), std::make_move_iterator(it));
    m_held.erase(m_held.begin(), it);
  }
  for (HeldEvent& e : ready)
  {
    if (!e.line.empty())
      WriteEventLine(e.line);
    if (e.on_final)
      e.on_final();
  }
}

void NetPlaySession::CompareSums()
{
  // Fields both we and someone else have a final checksum for.
  for (auto it = m_peer_sums.begin(); it != m_peer_sums.end();)
  {
    const auto own = m_own_sums.find(it->first);
    if (own == m_own_sums.end())
    {
      ++it;
      continue;
    }
    for (const auto& [pid, sum] : it->second)
    {
      const bool same = sum == own->second;
      Emit("neocode_check", Json()
                                .Add("field", static_cast<int64_t>(it->first))
                                .Add("player", static_cast<int>(pid))
                                .Add("match", same));
      // The first mismatch: tell the others where our memory is what (they do the same).
      if (!same && !m_blocks_sent)
      {
        m_blocks_sent = true;
        SendBlocks(it->first);
      }
    }
    it = m_peer_sums.erase(it);
  }
  // Ours only matter while a later one from the others can still come.
  while (m_own_sums.size() > 64)
    m_own_sums.erase(m_own_sums.begin());
  while (m_peer_sums.size() > 64)
    m_peer_sums.erase(m_peer_sums.begin());
}

constexpr size_t BLOCKS_PER_MESSAGE = 48;  // "neoblk" parts: ~0.8 KB each

void NetPlaySession::SendBlocks(u64 field)
{
  const auto own = m_own_blocks.find(field);
  if (own == m_own_blocks.end())
    return;
  const std::vector<u64>& blocks = own->second;
  for (size_t first = 0; first < blocks.size(); first += BLOCKS_PER_MESSAGE)
  {
    std::string list;
    for (size_t i = first; i < std::min(blocks.size(), first + BLOCKS_PER_MESSAGE); ++i)
      list += fmt::format("{}{:x}", i == first ? "" : ",", blocks[i]);
    SendControl(fmt::format("neoblk {} {} {} {}", field, first, blocks.size(), list));
  }
}

void NetPlaySession::CompareBlocks(u64 field, NetPlay::PlayerId pid)
{
  const auto own = m_own_blocks.find(field);
  const auto peer = m_peer_blocks.find({field, pid});
  if (own == m_own_blocks.end() || peer == m_peer_blocks.end() ||
      peer->second.size() != own->second.size())
  {
    return;
  }
  std::vector<std::string> differ;
  for (size_t i = 0; i < own->second.size(); ++i)
  {
    if (own->second[i] != peer->second[i])
      differ.push_back(Json::Escape(fmt::format("{:08X}", 0x80000000u + i * NeoCode::CHECKSUM_BLOCK)));
  }
  Emit("neocode_diff", Json()
                           .Add("field", static_cast<int64_t>(field))
                           .Add("player", static_cast<int>(pid))
                           .Add("block_size", static_cast<int>(NeoCode::CHECKSUM_BLOCK))
                           .AddRaw("blocks", JsonArray(differ)));
  m_peer_blocks.erase(peer);
}

void NetPlaySession::OnMsgStopGame()
{
  Emit("game_stopping");
}

void NetPlaySession::OnMsgPowerButton()
{
}

void NetPlaySession::OnPlayerConnect(const std::string& player)
{
  m_players_dirty = true;
  m_rebroadcast_state = true;  // late joiners need the current battle-state selection
  m_rebroadcast_save = true;   // ...and must prove their save matches
  m_rebroadcast_link = true;   // ...and need to know everyone's wired/Wi-Fi status
  m_rebroadcast_netcode = true;  // ...and the netcode
  m_rebroadcast_codes = true;    // ...and the lobby's optional codes
  m_rebroadcast_mode = true;     // ...and the mode
  Emit("player_joined", Json().Add("name", player));
}

void NetPlaySession::OnPlayerDisconnect(const std::string& player)
{
  {
    // Dolphin reuses player numbers: forget what this one told us (role, link).
    std::lock_guard lk(m_links_mutex);
    for (auto it = m_names.begin(); it != m_names.end();)
    {
      if (it->second == player)
      {
        m_roles.erase(it->first);
        m_links.erase(it->first);
        m_accounts.erase(it->first);
        it = m_names.erase(it);
      }
      else
      {
        ++it;
      }
    }
  }
  m_players_dirty = true;
  Emit("player_left", Json().Add("name", player));
}

void NetPlaySession::OnPadBufferChanged(u32 buffer)
{
  m_buffer = static_cast<int>(buffer);
  SetHudNetplayStats(-2, static_cast<int>(buffer));
  Emit("buffer_changed", Json().Add("buffer", buffer));
}

void NetPlaySession::OnHostInputAuthorityChanged(bool enabled)
{
  Emit("host_input_authority", Json().Add("enabled", enabled));
}

void NetPlaySession::OnDesync(u32 frame, const std::string& player)
{
  Emit("desync", Json().Add("frame", frame).Add("player", player));
}

void NetPlaySession::OnConnectionLost()
{
  Emit("connection_lost");
}

void NetPlaySession::OnConnectionError(const std::string& message)
{
  // NetPlayClient's text for ConnectionError::GameRunning.
  if (message == "The game is currently running.")
  {
    m_refused_game_running = true;
    Emit("error", Json().Add("code", "game_running"));
    return;
  }
  if (message == "The server and client's NetPlay versions are incompatible.")
  {
    Emit("error", Json().Add("code", "version_mismatch"));
    return;
  }
  Emit("error", Json().Add("code", "connection_error").Add("message", message));
}

void NetPlaySession::OnTraversalError(Common::TraversalClient::FailureReason error)
{
  Emit("error", Json().Add("code", "traversal_error").Add("reason", TraversalErrorString(error)));
}

void NetPlaySession::OnTraversalStateChanged(Common::TraversalClient::State)
{
  // Picked up by EmitRoom() on the next Pump().
}

void NetPlaySession::OnGameStartAborted()
{
  m_game_running = false;
  if (m_neo_slowed)
    NeoSyncSet(false, 0);
  StopAutoTicker();
  m_koth_start_aborted = true;
  Emit("game_start_aborted");
}

void NetPlaySession::OnGolferChanged(bool is_golfer, const std::string& golfer_name)
{
  Emit("golfer_changed", Json().Add("is_golfer", is_golfer).Add("name", golfer_name));
}

void NetPlaySession::OnTtlDetermined(u8)
{
}

bool NetPlaySession::IsRecording()
{
  return false;
}

// ---------------------------------------------------------------------------------------------
// Save-data check (host thread)

std::shared_ptr<const UICommon::GameFile> NetPlaySession::CurrentGame()
{
  std::lock_guard lk(m_game_mutex);
  if (!m_has_current_game)
    return nullptr;
  return FindGameFile(m_current_game);
}

u64 NetPlaySession::CurrentTitleID()
{
  const auto game = CurrentGame();
  return game ? game->GetTitleID() : 0;
}

std::string NetPlaySession::LocalSetupFingerprint()
{
  const auto game = CurrentGame();
  const std::string save = HashWiiSave(game ? game->GetTitleID() : 0);
  const std::string codes =
      game ? HashNetplayGeckoSetup(game->GetGameID(), game->GetRevision(), m_gecko_defaults,
                                   m_port_gecko, LobbyCodesFor(*game)) :
             "nogame";
  return save + "-" + codes;
}

void NetPlaySession::BroadcastSaveCheck()
{
  if (!m_client || m_game_running)
    return;
  m_host_save_hash = LocalSetupFingerprint();
  m_save_acks.clear();
  m_save_acks[m_client->GetLocalPlayerId()] = "ok";
  SendControl("save " + m_host_save_hash);
  m_players_dirty = true;
  EmitSaveData();
}

bool NetPlaySession::IsSaveDataReady()
{
  if (!m_server)
    return true;
  for (const NetPlay::Player* p : m_client->GetPlayers())
  {
    const auto it = m_save_acks.find(p->pid);
    if (it == m_save_acks.end() || it->second != "ok")
      return false;
  }
  return true;
}

void NetPlaySession::EmitSaveData()
{
  Json j;
  j.Add("host_hash", m_host_save_hash);
  if (m_server)
    j.Add("ready", IsSaveDataReady());
  else
    j.Add("local_status", m_save_local_status);
  Emit("save_data", j);
}

// ---------------------------------------------------------------------------------------------
// Battle-state sync (host thread)

std::string NetPlaySession::StatePath(const std::string& name) const
{
  return m_state_dir + "/" + name;
}

void NetPlaySession::SendControl(const std::string& body)
{
  m_client->SendChatMessage(std::string(CONTROL_MARKER) + body);
}

void NetPlaySession::CmdBattleState(const std::string& arg)
{
  if (m_game_running)
  {
    Emit("error", Json().Add("code", "not_allowed_in_game").Add("command", "battle_state"));
    return;
  }

  if (arg.empty() || arg == "none")
  {
    {
      std::lock_guard lk(m_game_mutex);
      m_battle_state.reset();
      m_battle_state_local_ok = false;
    }
    m_state_acks.clear();
    BroadcastBattleState();
    EmitBattleState();
    return;
  }

  if (!IsSafeStateName(arg) || m_state_dir.empty())
  {
    Emit("error", Json().Add("code", m_state_dir.empty() ? "no_state_dir" : "bad_state_name")
                      .Add("name", arg));
    return;
  }

  const std::optional<std::string> sha1 = HashFile(StatePath(arg));
  if (!sha1)
  {
    Emit("error", Json().Add("code", "state_file_missing").Add("name", arg));
    return;
  }

  {
    std::lock_guard lk(m_game_mutex);
    m_battle_state = BattleState{arg, *sha1};
    m_battle_state_local_ok = true;
  }
  m_state_acks.clear();
  m_state_acks[m_client->GetLocalPlayerId()] = "ok";
  BroadcastBattleState();
  EmitBattleState();
}

// --- The lobby's optional codes -------------------------------------------------------------

void NetPlaySession::SetLobbyCodes(const std::string& list)
{
  std::vector<std::string> on;
  std::string_view rest = list;
  while (!rest.empty())
  {
    const size_t bar = rest.find('|');
    std::string_view name = rest.substr(0, bar);
    while (!name.empty() && name.front() == ' ')
      name.remove_prefix(1);
    while (!name.empty() && name.back() == ' ')
      name.remove_suffix(1);
    if (!name.empty() && std::ranges::find(on, name) == on.end())
      on.emplace_back(name);
    rest = bar == std::string_view::npos ? std::string_view{} : rest.substr(bar + 1);
  }
  {
    std::lock_guard lk(m_game_mutex);
    m_lobby_codes = std::move(on);
  }
  EmitLobbyCodes();
}

// The lobby's mode for its codes: the host's own; a joiner's, the host's (its "mode" message).
std::string NetPlaySession::CodesMode()
{
  std::lock_guard lk(m_mode_mutex);
  return m_server ? m_mode : m_seen_mode;
}

std::vector<std::string> NetPlaySession::LobbyCodesFor(const UICommon::GameFile& game)
{
  std::vector<std::string> on;
  {
    std::lock_guard lk(m_game_mutex);
    on = m_lobby_codes;
  }
  if (m_server)
  {
    // Ranked and Battle Lounge: the competitive rules are always on ([Sparking.CompetitiveCodes]).
    if (m_ranked_lobby || m_koth)
    {
      for (std::string& n : CompetitiveCodeNames(game.GetGameID(), game.GetRevision()))
      {
        if (std::ranges::find(on, n) == on.end())
          on.push_back(std::move(n));
      }
    }
    // A rule for one mode ([Sparking.LobbyCodeModes], e.g. Team Battle's) only in that mode. The
    // host decides; joiners take the list it sends (BroadcastLobbyCodes), whatever mode they saw.
    const auto modes = LobbyCodeModes(game.GetGameID(), game.GetRevision());
    const std::string mode = CodesMode();
    std::erase_if(on, [&](const std::string& n) {
      const auto it = modes.find(n);
      return it != modes.end() && it->second != mode;
    });
  }
  // Only this game's lobby options, and never two of an exclusive group (the first one wins).
  const std::vector<std::string> allowed = LobbyCodeNames(game.GetGameID(), game.GetRevision());
  std::erase_if(on, [&](const std::string& n) { return std::ranges::find(allowed, n) == allowed.end(); });
  const std::vector<std::string> clash = ExclusiveGroupConflicts(game.GetGameID(), game.GetRevision(), on);
  std::erase_if(on, [&](const std::string& n) { return std::ranges::find(clash, n) != clash.end(); });
  return on;
}

void NetPlaySession::BroadcastLobbyCodes()
{
  // What the joiners' games run: the host's choice plus the forced rules, for this mode.
  std::string list;
  if (const auto game = CurrentGame())
  {
    for (const std::string& n : LobbyCodesFor(*game))
      list += (list.empty() ? "" : "|") + n;
  }
  else
  {
    std::lock_guard lk(m_game_mutex);
    for (const std::string& n : m_lobby_codes)
      list += (list.empty() ? "" : "|") + n;
  }
  SendControl(list.empty() ? std::string("codes") : "codes " + list);
}

void NetPlaySession::EmitLobbyCodes()
{
  // available: this game's lobby options for the lobby's mode; on: the ones switched on;
  // forced: the ones always on here (ranked / Battle Lounge), which the host can't switch off.
  std::vector<std::string> available, on, forced;
  if (const auto game = CurrentGame())
  {
    const auto modes = LobbyCodeModes(game->GetGameID(), game->GetRevision());
    const std::string mode = CodesMode();
    const std::vector<std::string> competitive =
        (m_ranked_lobby || m_koth) ? CompetitiveCodeNames(game->GetGameID(), game->GetRevision()) :
                                     std::vector<std::string>{};
    const std::vector<std::string> on_now = LobbyCodesFor(*game);
    for (const std::string& n : LobbyCodeNames(game->GetGameID(), game->GetRevision()))
    {
      // (one that's on is always shown: a joiner may get the list before the host's mode)
      const auto it = modes.find(n);
      if (it != modes.end() && it->second != mode && std::ranges::find(on_now, n) == on_now.end())
        continue;
      available.push_back(Json::Escape(n));
      if (std::ranges::find(competitive, n) != competitive.end())
        forced.push_back(Json::Escape(n));
    }
    for (const std::string& n : on_now)
      on.push_back(Json::Escape(n));
  }
  Emit("lobby_codes", Json()
                          .AddRaw("available", JsonArray(available))
                          .AddRaw("on", JsonArray(on))
                          .AddRaw("forced", JsonArray(forced)));
}

void NetPlaySession::SetMode(const std::string& mode)
{
  if (mode != m_mode)
  {
    {
      std::lock_guard lk(m_mode_mutex);
      m_mode = mode;
    }
    m_mode_state_applied = false;  // the mode's battle state, on the next pump (sent to everyone)
    if (m_index)
    {
      // Listed again under the new mode a moment later (several switches: listed once).
      m_index->Remove();
      m_index.reset();
      m_index_added = false;
    }
    m_relist_at = std::chrono::steady_clock::now() + std::chrono::seconds(2);
  }
  m_rebroadcast_mode = true;
  Emit("lobby_mode", Json().Add("mode", m_mode));
  // Rules for one mode (Team Battle's) come and go with it: everyone gets the new list and
  // checks their setup again.
  m_rebroadcast_codes = true;
  m_rebroadcast_save = true;
  EmitLobbyCodes();
}

void NetPlaySession::BroadcastBattleState()
{
  std::optional<BattleState> state;
  {
    std::lock_guard lk(m_game_mutex);
    state = m_battle_state;
  }
  SendControl(state ? fmt::format("state {} {}", state->name, state->sha1) : "state none");
}

void NetPlaySession::HandleControlMessage(NetPlay::PlayerId from, const std::string& body)
{
  if (!m_client || from == m_client->GetLocalPlayerId())
    return;

  const std::vector<std::string> parts = SplitSpaces(body);
  if (parts.empty())
    return;

  if (parts[0] == "state" && !m_server)
  {
    // Only the host (pid 1) may select the battle state.
    if (from != 1)
      return;

    if (parts.size() == 2 && parts[1] == "none")
    {
      {
        std::lock_guard lk(m_game_mutex);
        m_battle_state.reset();
        m_battle_state_local_ok = false;
      }
      EmitBattleState();
      return;
    }
    if (parts.size() != 3 || !IsSafeStateName(parts[1]))
      return;

    const BattleState wanted{parts[1], parts[2]};
    const std::optional<std::string> local =
        m_state_dir.empty() ? std::nullopt : HashFile(StatePath(wanted.name));
    const std::string status = !local ? "missing" : (*local == wanted.sha1 ? "ok" : "mismatch");
    {
      std::lock_guard lk(m_game_mutex);
      m_battle_state = wanted;
      m_battle_state_local_ok = status == "ok";
    }
    SendControl(fmt::format("ack {} {}", wanted.sha1, status));
    EmitBattleState();
  }
  else if (parts[0] == "mode" && parts.size() == 2 && !m_server)
  {
    if (from != 1 || (parts[1] != "single" && parts[1] != "team"))
      return;
    bool changed;
    {
      std::lock_guard lk(m_mode_mutex);
      changed = m_seen_mode != parts[1];
      m_seen_mode = parts[1];
    }
    if (changed)
    {
      Emit("lobby_mode", Json().Add("mode", parts[1]));
      EmitLobbyCodes();   // (the options shown follow the mode)
    }
    return;
  }
  else if (parts[0] == "codes" && !m_server)
  {
    if (from != 1)
      return;
    SetLobbyCodes(body.size() > 6 ? body.substr(6) : std::string{});
    return;
  }
  else if (parts[0] == "neospeed" && parts.size() == 3 && m_server)
  {
    NoteNeoSpeed(from, std::atof(parts[1].c_str()), std::atof(parts[2].c_str()));
    return;
  }
  else if (parts[0] == "netcode" && parts.size() == 2 && !m_server)
  {
    if (from != 1)
      return;
    const bool neocode = parts[1] == "neocode";
    if (neocode != m_neocode.exchange(neocode))
      Emit("netcode", Json().Add("mode", neocode ? "neocode" : "delay"));
    return;
  }
  else if (parts[0] == "neoblk" && parts.size() == 5)
  {
    // "neoblk <field> <first> <total> h,h,...": a part of another player's checksum pieces.
    u64 field = 0, first = 0, total = 0;
    std::from_chars(parts[1].data(), parts[1].data() + parts[1].size(), field);
    std::from_chars(parts[2].data(), parts[2].data() + parts[2].size(), first);
    std::from_chars(parts[3].data(), parts[3].data() + parts[3].size(), total);
    if (total == 0 || total > 4096 || first >= total)
      return;
    std::lock_guard lk(m_sums_mutex);
    std::vector<u64>& blocks = m_peer_blocks[{field, from}];
    blocks.resize(total, ~0ull);
    std::string_view rest = parts[4];
    for (u64 i = first; i < total && !rest.empty(); ++i)
    {
      const size_t comma = rest.find(',');
      const std::string_view hex = rest.substr(0, comma);
      std::from_chars(hex.data(), hex.data() + hex.size(), blocks[i], 16);
      rest = comma == std::string_view::npos ? std::string_view{} : rest.substr(comma + 1);
    }
    if (first + BLOCKS_PER_MESSAGE >= total)   // the last part: compare
      CompareBlocks(field, from);
    while (m_peer_blocks.size() > 8)
      m_peer_blocks.erase(m_peer_blocks.begin());
    return;
  }
  else if (parts[0] == "neosum" && parts.size() == 3)
  {
    u64 field = 0, sum = 0;
    std::from_chars(parts[1].data(), parts[1].data() + parts[1].size(), field);
    std::from_chars(parts[2].data(), parts[2].data() + parts[2].size(), sum, 16);
    std::lock_guard lk(m_sums_mutex);
    m_peer_sums[field][from] = sum;
    CompareSums();
    return;
  }
  else if (parts[0] == "role" && parts.size() == 2)
  {
    {
      std::lock_guard lk(m_links_mutex);
      m_roles[from] = parts[1] == "spectator" ? "spectator" : "player";
    }
    m_players_dirty = true;
    return;
  }
  else if (parts[0] == "koth" && !m_server)
  {
    if (from != 1)
      return;
    if (const auto view = KothView::Parse(parts); view && body != m_last_koth)
    {
      m_seen_koth_cap = view->cap;  // (replays: a joiner learns the mode from it)
      m_last_koth = body;
      EmitKoth(*view);
    }
    return;
  }
  else if (parts[0] == "kothset" && parts.size() == 6 && !m_server)
  {
    if (from != 1)
      return;
    const auto name_of = [&](const std::string& pid) {
      for (const NetPlay::Player* p : m_client->GetPlayers())
      {
        if (p->pid == static_cast<NetPlay::PlayerId>(std::atoi(pid.c_str())))
          return p->name;
      }
      return std::string("?");
    };
    ReplaySetDecided(name_of(parts[1]), name_of(parts[2]), std::atoi(parts[4].c_str()),
                     std::atoi(parts[5].c_str()));
    Emit("koth_set", Json()
                         .Add("winner", name_of(parts[1]))
                         .Add("loser", name_of(parts[2]))
                         .Add("streak", std::atoi(parts[3].c_str()))
                         .AddRaw("wins", fmt::format("[{},{}]", std::atoi(parts[4].c_str()),
                                                     std::atoi(parts[5].c_str()))));
    return;
  }
  else if (parts[0] == "reject" && parts.size() == 3 && !m_server)
  {
    if (from != 1 || std::atoi(parts[1].c_str()) != m_client->GetLocalPlayerId())
      return;
    {
      std::lock_guard lk(m_links_mutex);
      m_reject_reason = parts[2] == "spectators_full" || parts[2] == "training_solo" ||
                                parts[2] == "ranked_no_spectators" ?
                             std::string(parts[2]) :
                             "lobby_full";
    }
    m_rejected = true;
    return;
  }
  else if (parts[0] == "kothko" && parts.size() == 3 && m_server && m_koth)
  {
    // A player's own KO count this set: only the two on pads count.
    for (int slot = 0; slot < 2; ++slot)
    {
      if (m_client->GetPadMapping()[slot] != from)
        continue;
      for (int port = 0; port < 2; ++port)
        m_ko_reports[slot][port] = std::max(0, std::atoi(parts[port + 1].c_str()));
    }
    return;
  }
  else if (parts[0] == "kothstep" && parts.size() == 3 && !m_server)
  {
    if (from != 1)
      return;
    std::string who = "?";
    for (const NetPlay::Player* p : m_client->GetPlayers())
    {
      if (p->pid == static_cast<NetPlay::PlayerId>(std::atoi(parts[1].c_str())))
        who = p->name;
    }
    Emit("koth_step_down", Json().Add("name", who).Add("forfeit", parts[2] == "1"));
    return;
  }
  else if (parts[0] == "kothstepdown" && m_server && m_koth && !m_ranked)
  {
    std::lock_guard lk(m_step_down_mutex);
    m_step_down.push_back(from);
    return;
  }
  else if (parts[0] == "askstart" && !m_server)
  {
    if (from != 1)
      return;
    std::string host = "?";
    for (const NetPlay::Player* p : m_client->GetPlayers())
    {
      if (p->pid == from)
        host = p->name;
    }
    Emit("start_asked", Json().Add("from", host));
    return;
  }
  else if (parts[0] == "startanswer" && parts.size() == 2 && m_server)
  {
    if (!m_asked_start.exchange(false))
      return;
    std::string who = "?";
    for (const NetPlay::Player* p : m_client->GetPlayers())
    {
      if (p->pid == from)
        who = p->name;
    }
    Emit("start_answered", Json().Add("accepted", parts[1] == "yes").Add("name", who));
    return;
  }
  else if (parts[0] == "account" && parts.size() == 2)
  {
    if (!IsAccountName(parts[1]))
      return;
    {
      std::lock_guard lk(m_links_mutex);
      m_accounts[from] = parts[1];
    }
    m_players_dirty = true;
    return;
  }
  else if (parts[0] == "link" && parts.size() == 2)
  {
    static constexpr std::array<std::string_view, 4> known = {"wired", "wireless", "virtual",
                                                               "unknown"};
    {
      std::lock_guard lk(m_links_mutex);
      m_links[from] = std::ranges::find(known, parts[1]) != known.end() ? parts[1] : "unknown";
    }
    m_players_dirty = true;
    PushHudPlayers();
    return;
  }
  else if (parts[0] == "save" && !m_server && parts.size() == 2)
  {
    if (from != 1)
      return;
    // Fingerprint = "<save>-<gecko codes>"; report which half differs.
    const std::string local = LocalSetupFingerprint();
    const auto split = [](const std::string& f) {
      const size_t dash = f.rfind('-');
      return std::pair{f.substr(0, dash), dash == std::string::npos ? "" : f.substr(dash + 1)};
    };
    const auto [local_save, local_codes] = split(local);
    const auto [host_save, host_codes] = split(parts[1]);
    m_host_save_hash = parts[1];
    if (local == parts[1])
      m_save_local_status = "ok";
    else if (local_save != host_save)
      m_save_local_status = local_save == "missing" ? "missing" : "mismatch";
    else
      m_save_local_status = "codes_mismatch";
    SendControl(fmt::format("save_ack {} {}", parts[1], m_save_local_status));
    EmitSaveData();
    return;
  }
  else if (parts[0] == "save_ack" && m_server && parts.size() == 3)
  {
    if (parts[1] != m_host_save_hash)
      return;  // stale reply to an older check
    m_save_acks[from] = parts[2];
    m_players_dirty = true;
    EmitSaveData();
    return;
  }
  else if (parts[0] == "ack" && m_server && parts.size() == 3)
  {
    std::lock_guard lk(m_game_mutex);
    // Ignore acks for a selection that has since changed.
    if (!m_battle_state || parts[1] != m_battle_state->sha1)
      return;
    m_state_acks[from] = parts[2];
  }
  else
  {
    return;
  }

  if (m_server)
  {
    m_players_dirty = true;
    EmitBattleState();
  }
}

bool NetPlaySession::IsBattleStateReady()
{
  for (const NetPlay::Player* p : m_client->GetPlayers())
  {
    const auto it = m_state_acks.find(p->pid);
    if (it == m_state_acks.end() || it->second != "ok")
      return false;
  }
  return true;
}

void NetPlaySession::EmitBattleState()
{
  std::optional<BattleState> state;
  bool local_ok;
  {
    std::lock_guard lk(m_game_mutex);
    state = m_battle_state;
    local_ok = m_battle_state_local_ok;
  }

  Json j;
  j.Add("active", state.has_value());
  if (state)
    j.Add("name", state->name).Add("sha1", state->sha1).Add("local_ok", local_ok);
  if (m_server && state)
    j.Add("ready", IsBattleStateReady());
  Emit("battle_state", j);
}

std::shared_ptr<const UICommon::GameFile>
NetPlaySession::FindGameFile(const NetPlay::SyncIdentifier& sync_identifier,
                             NetPlay::SyncIdentifierComparison* found)
{
  NetPlay::SyncIdentifierComparison temp;
  if (!found)
    found = &temp;
  *found = NetPlay::SyncIdentifierComparison::DifferentGame;

  // m_games is immutable after Start(), so this is safe from any thread.
  for (const auto& game : m_games)
  {
    *found = std::min(*found, game->CompareSyncIdentifier(sync_identifier));
    if (*found == NetPlay::SyncIdentifierComparison::SameGame)
      return game;
  }
  return nullptr;
}

std::string NetPlaySession::FindGBARomPath(const std::array<u8, 20>&, std::string_view, int)
{
  return {};  // No GBA link support in the Sparking frontend.
}

void NetPlaySession::ShowGameDigestDialog(const std::string&)
{
}

void NetPlaySession::SetGameDigestProgress(int, int)
{
}

void NetPlaySession::SetGameDigestResult(int, const std::string&)
{
}

void NetPlaySession::AbortGameDigest()
{
}

void NetPlaySession::OnIndexAdded(bool, std::string)
{
}

void NetPlaySession::OnIndexRefreshFailed(std::string)
{
}

void NetPlaySession::ShowChunkedProgressDialog(const std::string& title, u64 data_size,
                                               std::span<const int>)
{
  // Save data / code sync before boot. Surfacing it lets the frontend show a loading bar.
  Emit("sync_begin", Json().Add("title", title).Add("bytes", static_cast<int64_t>(data_size)));
}

void NetPlaySession::HideChunkedProgressDialog()
{
  Emit("sync_end");
}

void NetPlaySession::SetChunkedProgress(int pid, u64 progress)
{
  Emit("sync_progress",
       Json().Add("pid", pid).Add("bytes", static_cast<int64_t>(progress)));
}

void NetPlaySession::SetHostWiiSyncData(std::vector<u64> titles, std::string redirect_folder)
{
  // Same as NetPlayDialog: lets the host write synced Wii saves back after the session.
  if (m_client)
    m_client->SetWiiSyncData(nullptr, std::move(titles), std::move(redirect_folder));
}

LinkQuality NetPlaySession::QualityOf(NetPlay::PlayerId pid, u32 current_ping)
{
  std::vector<u32> samples;
  {
    std::lock_guard lk(m_quality_mutex);
    if (const auto it = m_ping_samples.find(pid); it != m_ping_samples.end())
      samples = it->second;
  }
  LinkQuality q;
  if (samples.size() < 3)
  {
    q.rating = "measuring";
    return q;
  }
  u32 total = 0;
  for (size_t i = 1; i < samples.size(); ++i)
    total += samples[i] > samples[i - 1] ? samples[i] - samples[i - 1] : samples[i - 1] - samples[i];
  q.jitter_ms = static_cast<int>((total + (samples.size() - 1) / 2) / (samples.size() - 1));
  const u32 peak = *std::ranges::max_element(samples);
  // Thresholds for a 1-2 frame buffer fighting game: steady and low = good.
  if (current_ping <= 80 && q.jitter_ms <= 8 && peak <= 120)
    q.rating = "good";
  else if (current_ping <= 150 && q.jitter_ms <= 20 && peak <= 250)
    q.rating = "ok";
  else
    q.rating = "poor";
  return q;
}

void NetPlaySession::PushHudPlayers()
{
  if (!m_client)
    return;
  std::array<std::string, 2> links{"unknown", "unknown"};
  const auto& pad_map = m_client->GetPadMapping();
  for (int i = 0; i < 2; ++i)
    links[i] = LinkOf(pad_map[i]);
  SetHudLinks(links);
}

std::string NetPlaySession::LinkOf(NetPlay::PlayerId pid)
{
  std::lock_guard lk(m_links_mutex);
  const auto it = m_links.find(pid);
  return it == m_links.end() ? std::string("unknown") : it->second;
}

int NetPlaySession::PlayerCount()
{
  return m_client ? static_cast<int>(m_client->GetPlayers().size()) : 0;
}

int NetPlaySession::ListingCount()
{
  if (!m_client)
    return 0;
  if (m_koth && m_server)
  {
    // The 2 on pads count as players; the line and watchers as spectators.
    const int total = static_cast<int>(m_client->GetPlayers().size());
    const int pads = std::min<int>(static_cast<int>(m_line.size()), MAX_PLAYERS);
    return pads + 10 * std::clamp(total - pads, 0, 9);
  }
  int players = 0, spectators = 0;
  for (const NetPlay::Player* p : m_client->GetPlayers())
  {
    if (!p->IsHost() && RoleOf(p->pid) == "spectator")
      ++spectators;
    else
      ++players;
  }
  return std::min(players, 9) + 10 * spectators;
}

int NetPlaySession::LocalGcPort()
{
  if (!m_client)
    return 0;
  const auto& pad_map = m_client->GetPadMapping();
  for (int i = 0; i < 4; ++i)
  {
    if (pad_map[i] == m_client->GetLocalPlayerId())
      return i + 1;
  }
  return 0;
}

void NetPlaySession::UpdatePublicListing()
{
  if (!m_public || !m_server || m_index_failed || std::chrono::steady_clock::now() < m_relist_at)
    return;

  if (!m_index_added)
  {
    // What others use to join: the traversal room code, or (direct hosting) an address.
    std::string server_id;
    if (m_use_traversal)
    {
      if (!Common::g_TraversalClient ||
          Common::g_TraversalClient->GetState() != Common::TraversalClient::State::Connected)
      {
        return;  // try again on the next pump
      }
      const auto host_id = Common::g_TraversalClient->GetHostID();
      server_id.assign(host_id.begin(), host_id.end());
    }
    else
    {
      server_id = m_public_address;
      if (server_id.empty())
      {
        m_index_failed = true;
        Emit("public", Json().Add("listed", false).Add("error", "no_public_address"));
        return;
      }
    }

    ::NetPlaySession listing;
    listing.name = MakeLobbyName(m_mode, m_local_link, m_nickname, m_koth);
    listing.region = m_region;
    listing.method = m_use_traversal ? "traversal" : "direct";
    listing.server_id = server_id;
    {
      std::lock_guard lk(m_game_mutex);
      listing.game_id = !m_current_game_name.empty() ? m_current_game_name :
                        !m_host_game_name.empty()    ? m_host_game_name :
                                                       "UNKNOWN";
    }
    listing.player_count = ListingCount();
    listing.port = m_server->GetPort();
    listing.in_game = m_game_running;

    m_index = std::make_unique<NetPlayIndex>();
    if (!m_index->Add(listing))
    {
      m_index_failed = true;
      Emit("public", Json().Add("listed", false).Add("error", m_index->GetLastError()));
      m_index.reset();
      return;
    }
    m_index->SetErrorCallback([] { Emit("public", Json().Add("listed", false).Add("error", "lost")); });
    m_index_added = true;
    Emit("public", Json()
                       .Add("listed", true)
                       .Add("mode", m_mode)
                       .Add("region", m_region)
                       .Add("name", listing.name));
    return;
  }

  // Kept fresh by NetPlayIndex's own 5-second heartbeat.
  m_index->SetPlayerCount(ListingCount());
  std::lock_guard lk(m_game_mutex);
  if (!m_current_game_name.empty())
    m_index->SetGame(m_current_game_name);
}

void NetPlaySession::ApplyModeBattleState()
{
  if (m_mode_state_applied || m_mode == "any" || m_state_dir.empty())
    return;
  const auto game = CurrentGame();
  if (!game)
    return;
  m_mode_state_applied = true;
  // [Sparking.Modes] in the game ini: Single / Team / Training = <state file>
  const char* key = m_mode == "single" ? "Single" : m_mode == "team" ? "Team" : "Training";
  std::string file;
  for (const Common::IniFile& ini : {SConfig::LoadLocalGameIni(game->GetGameID(), game->GetRevision()),
                                     SConfig::LoadDefaultGameIni(game->GetGameID(), game->GetRevision())})
  {
    const Common::IniFile::Section* section = ini.GetSection("Sparking.Modes");
    if (section && section->Get(key, &file) && !file.empty())
      break;
    file.clear();
  }
  if (file.empty())
    return;
  Emit("mode", Json().Add("mode", m_mode).Add("battle_state", file));
  CmdBattleState(file);
}

// --- King of the Hill ----------------------------------------------------------------------

std::string NetPlaySession::KothView::ToControl() const
{
  std::string ids;
  for (const NetPlay::PlayerId pid : line)
    ids += (ids.empty() ? "" : ",") + std::to_string(static_cast<int>(pid));
  return fmt::format("koth {} {} {} {} {} {} {} {}", state, cap, streak, static_cast<int>(champion),
                     wins[0], wins[1], next_in, ids.empty() ? "-" : ids);
}

std::optional<NetPlaySession::KothView>
NetPlaySession::KothView::Parse(const std::vector<std::string>& parts)
{
  if (parts.size() != 9 || parts[0] != "koth")
    return std::nullopt;
  static constexpr std::array<std::string_view, 5> STATES = {"waiting", "ready", "next", "playing",
                                                             "decided"};
  if (std::ranges::find(STATES, parts[1]) == STATES.end())
    return std::nullopt;
  KothView v;
  v.state = parts[1];
  v.cap = std::atoi(parts[2].c_str());
  v.streak = std::atoi(parts[3].c_str());
  v.champion = static_cast<NetPlay::PlayerId>(std::atoi(parts[4].c_str()));
  v.wins = {std::atoi(parts[5].c_str()), std::atoi(parts[6].c_str())};
  v.next_in = std::atoi(parts[7].c_str());
  if (parts[8] != "-")
  {
    for (const std::string& id : SplitString(parts[8], ','))
    {
      if (v.line.size() < static_cast<size_t>(KOTH_MAX_PEOPLE))
        v.line.push_back(static_cast<NetPlay::PlayerId>(std::atoi(id.c_str())));
    }
  }
  return v;
}

void NetPlaySession::KothMap(NetPlay::PadMappingArray& map, bool& changed,
                             const std::vector<const NetPlay::Player*>& players)
{
  const auto now = std::chrono::steady_clock::now();
  const auto find_player = [&](NetPlay::PlayerId pid) -> const NetPlay::Player* {
    for (const NetPlay::Player* p : players)
    {
      if (p->pid == pid)
        return p;
    }
    return nullptr;
  };
  // Whoever left (or whose number now belongs to someone else) leaves the line.
  std::erase_if(m_line, [&](const LineEntry& e) {
    const NetPlay::Player* p = find_player(e.pid);
    return !p || p->name != e.name || (!p->IsHost() && RoleOf(e.pid) == "spectator");
  });

  int watchers = 0;
  for (const NetPlay::Player* p : players)
  {
    m_first_seen.try_emplace(p->pid, now);
    if (m_kick_at.contains(p->pid))
      continue;
    if (std::ranges::any_of(m_line, [&](const LineEntry& e) { return e.pid == p->pid; }))
      continue;
    std::string role = p->IsHost() ? "player" : RoleOf(p->pid);
    if (role == "pending")
    {
      if (now - m_first_seen[p->pid] < std::chrono::seconds(3))
        continue;
      role = "player";
    }
    if (role == "spectator")
    {
      // Watchers never get in line or on a pad. Ranked: nobody watches.
      if (m_ranked)
      {
        RejectPlayer(p->pid, "ranked_no_spectators");
        continue;
      }
      if (++watchers > MAX_SPECTATORS)
      {
        --watchers;
        RejectPlayer(p->pid, "spectators_full");
      }
      else if (static_cast<int>(m_line.size()) + watchers > KOTH_MAX_PEOPLE)
      {
        --watchers;
        RejectPlayer(p->pid, "lobby_full");
      }
      continue;
    }
    const int max_people = m_ranked ? MAX_PLAYERS : KOTH_MAX_PEOPLE;
    if (static_cast<int>(m_line.size()) + watchers >= max_people)
    {
      RejectPlayer(p->pid, "lobby_full");
      continue;
    }
    m_line.push_back({p->pid, p->name});  // newcomers wait at the back
  }

  // Pad 1 = champion, pad 2 = challenger; everyone else in line waits without a pad.
  for (int i = 0; i < MAX_PLAYERS; ++i)
  {
    const NetPlay::PlayerId want = i < static_cast<int>(m_line.size()) ? m_line[i].pid : 0;
    if (map[i] != want)
    {
      map[i] = want;
      changed = true;
    }
  }
}

bool NetPlaySession::KothReadyToStart()
{
  bool has_battle_state;
  {
    std::lock_guard lk(m_game_mutex);
    has_battle_state = m_battle_state.has_value();
  }
  return m_client->DoAllPlayersHaveGame() && IsSaveDataReady() &&
         (!has_battle_state || IsBattleStateReady());
}

NetPlaySession::KothView NetPlaySession::CurrentKothView()
{
  KothView v;
  v.cap = m_koth_cap;
  v.streak = m_streak;
  v.champion = m_champion;
  v.wins = m_set_wins;
  for (const LineEntry& e : m_line)
    v.line.push_back(e.pid);
  if (m_set_live)
  {
    v.state = m_set_decided ? "decided" : "playing";
    // The line during a set is the one it started with: pads 1-2 are the two fighting.
  }
  else if (m_line.size() < 2)
  {
    v.state = "waiting";
  }
  else if (m_koth_paused)
  {
    v.state = "ready";
  }
  else
  {
    v.state = "next";
    if (m_next_set_at)
    {
      const auto left = *m_next_set_at - std::chrono::steady_clock::now();
      v.next_in = std::max<int>(
          0, static_cast<int>(
                 (std::chrono::duration_cast<std::chrono::milliseconds>(left).count() + 999) / 1000));
    }
  }
  return v;
}

void NetPlaySession::BroadcastKoth(bool force)
{
  if (!m_koth || !m_server || !m_client)
    return;
  const KothView view = CurrentKothView();
  const std::string control = view.ToControl();
  const auto now = std::chrono::steady_clock::now();
  const bool changed = control != m_last_koth;
  // Re-sent every 2 s too, so newcomers learn the line without asking.
  if (force || changed || now - m_last_koth_send > std::chrono::seconds(2))
  {
    SendControl(control);
    m_last_koth_send = now;
  }
  if (changed || force)
  {
    m_last_koth = control;
    EmitKoth(view);
  }
}

void NetPlaySession::EmitKoth(const KothView& view)
{
  std::map<NetPlay::PlayerId, std::string> names;
  for (const NetPlay::Player* p : m_client->GetPlayers())
    names[p->pid] = p->name;
  const NetPlay::PlayerId me = m_client->GetLocalPlayerId();
  std::vector<std::string> line;
  int local_pos = -1;
  for (size_t i = 0; i < view.line.size(); ++i)
  {
    const auto it = names.find(view.line[i]);
    if (view.line[i] == me)
      local_pos = static_cast<int>(i);
    line.push_back(Json()
                       .Add("pid", static_cast<int>(view.line[i]))
                       .Add("name", it == names.end() ? std::string("?") : it->second)
                       .Add("pos", static_cast<int>(i))
                       .Str());
  }
  m_in_koth_line = local_pos >= 0;
  const auto champ = names.find(view.champion);
  Emit("koth", Json()
                   .Add("state", view.state)
                   .Add("cap", view.cap)
                   .Add("streak", view.streak)
                   .Add("champion", champ == names.end() || view.streak == 0 ? std::string() :
                                                                               champ->second)
                   .AddRaw("wins", fmt::format("[{},{}]", view.wins[0], view.wins[1]))
                   .Add("next_in", view.next_in)
                   .AddRaw("line", JsonArray(line))
                   .Add("local_pos", local_pos)
                   .Add("max", KOTH_MAX_PEOPLE));
}

void NetPlaySession::PumpKoth()
{
  if (!m_koth || !m_server || !m_client)
    return;
  const auto now = std::chrono::steady_clock::now();
  constexpr auto BREAK = std::chrono::seconds(10);  // between sets: time for people to join

  if (m_koth_start_aborted.exchange(false) && m_set_live && !m_game_running)
  {
    m_set_live = false;
    m_next_set_at = now + std::chrono::seconds(5);
  }

  if (m_set_live)
  {
    KothStepDowns();
    if (!m_set_decided)
    {
      // The host's own count only if it's fighting; and the two players' own counts.
      std::array<int, 2> wins{};
      const int local = HudLocalPort();
      if (local == 1 || local == 2)
        wins = {HudPortWins(1) - m_set_base[0], HudPortWins(2) - m_set_base[1]};
      for (const auto& slot : m_ko_reports)
        for (int port = 0; port < 2; ++port)
          wins[port] = std::max(wins[port], slot[port].load());
      m_set_wins = wins;
      for (int i = 0; i < 2 && !m_set_decided; ++i)
      {
        if (m_set_wins[i] >= m_koth_cap)
          DecideSet(i, "ko");
      }
    }
    if (m_set_stop_at && now >= *m_set_stop_at)
    {
      m_set_stop_at.reset();
      if (m_game_running)
        m_client->RequestStopGameForEveryone();
    }
    BroadcastKoth(false);
    return;
  }

  // Between sets.
  KothStepDowns();
  if (!m_koth_paused)
  {
    if (m_line.size() < 2 || !m_next_set_at)
    {
      m_next_set_at = now + BREAK;  // a fresh break once there's someone to fight
    }
    else if (now >= *m_next_set_at && KothReadyToStart())
    {
      m_next_set_at.reset();
      CmdStart(false);
      return;
    }
  }
  BroadcastKoth(false);
}

// The set is over: the player on pad `winner_slot` + 1 won. Let the KO play out, then end the
// game for everyone (OnSetEnded rotates the line).
void NetPlaySession::DecideSet(int winner_slot, const std::string& reason)
{
  const int i = winner_slot;
  m_set_decided = true;
  m_set_winner_port = i + 1;
  m_set_stop_at = std::chrono::steady_clock::now() + std::chrono::seconds(reason == "ko" ? 4 : 1);
  const LineEntry& winner = m_set_players[i];
  const LineEntry& loser = m_set_players[1 - i];
  const int streak = i == 0 && m_streak > 0 && m_champion == winner.pid ? m_streak + 1 : 1;
  ReplaySetDecided(winner.name, loser.name, m_set_wins[i], m_set_wins[1 - i]);
  SendControl(fmt::format("kothset {} {} {} {} {}", static_cast<int>(winner.pid),
                          static_cast<int>(loser.pid), streak, m_set_wins[i], m_set_wins[1 - i]));
  Emit("koth_set", Json()
                       .Add("winner", winner.name)
                       .Add("loser", loser.name)
                       .Add("streak", streak)
                       .Add("reason", reason)
                       .AddRaw("wins", fmt::format("[{},{}]", m_set_wins[i], m_set_wins[1 - i])));
}

// "Step down": to the back of the line. One of the two fighting forfeits the set (the other
// wins it; the line then rotates as after any set: this player to the back).
void NetPlaySession::KothStepDowns()
{
  std::vector<NetPlay::PlayerId> pids;
  {
    std::lock_guard lk(m_step_down_mutex);
    pids.swap(m_step_down);
  }
  for (const NetPlay::PlayerId pid : pids)
  {
    const auto it = std::ranges::find_if(m_line, [&](const LineEntry& e) { return e.pid == pid; });
    if (it == m_line.end())
      continue;
    const std::string name = it->name;
    if (m_set_live)
    {
      const int slot = m_set_players[0].pid == pid ? 0 : m_set_players[1].pid == pid ? 1 : -1;
      if (slot >= 0)
      {
        if (!m_set_decided)
          DecideSet(1 - slot, "stepped_down");
        Emit("koth_step_down", Json().Add("name", name).Add("forfeit", true));
        SendControl(fmt::format("kothstep {} 1", static_cast<int>(pid)));
        continue;
      }
    }
    const LineEntry entry = *it;
    m_line.erase(it);
    m_line.push_back(entry);
    if (!m_set_live && m_champion == pid)
    {
      m_champion = 0;
      m_streak = 0;
    }
    m_players_dirty = true;
    Emit("koth_step_down", Json().Add("name", name).Add("forfeit", false));
    SendControl(fmt::format("kothstep {} 0", static_cast<int>(pid)));
  }
  if (!pids.empty())
    BroadcastKoth(true);
}

void NetPlaySession::OnSetEnded()
{
  if (!m_set_live)
    return;
  m_set_live = false;
  m_set_stop_at.reset();
  const auto now = std::chrono::steady_clock::now();
  const auto players = m_client->GetPlayers();
  const auto present = [&](const LineEntry& e) {
    return std::ranges::any_of(players, [&](const NetPlay::Player* p) {
      return p->pid == e.pid && p->name == e.name;
    });
  };
  const auto remove = [&](const LineEntry& e) {
    std::erase_if(m_line, [&](const LineEntry& x) { return x.pid == e.pid; });
  };

  if (m_set_decided)
  {
    const int w = m_set_winner_port - 1;
    const LineEntry winner = m_set_players[w];
    const LineEntry loser = m_set_players[1 - w];
    // Winner keeps / takes pad 1, the loser goes to the back, the next in line gets pad 2.
    remove(winner);
    remove(loser);
    if (present(winner))
      m_line.insert(m_line.begin(), winner);
    if (present(loser))
      m_line.push_back(loser);
    m_streak = w == 0 && m_streak > 0 && m_champion == winner.pid ? m_streak + 1 : 1;
    m_champion = winner.pid;
    m_next_set_at = now + std::chrono::seconds(10);
    if (m_ranked)
    {
      // One ranked match per Start: back to the lobby, the host starts the next one.
      m_koth_paused = true;
      m_next_set_at.reset();
    }
  }
  else if (!present(m_set_players[0]) || !present(m_set_players[1]))
  {
    // Someone on a pad left: nobody won. The next in line steps up on its own.
    if (!present(m_set_players[0]) || m_champion != m_set_players[0].pid)
    {
      m_streak = 0;
      m_champion = 0;
    }
    m_next_set_at = now + std::chrono::seconds(10);
    if (m_ranked)
    {
      m_koth_paused = true;
      m_next_set_at.reset();
    }
  }
  else
  {
    // Stopped by hand: the ladder waits for the host's Start.
    m_koth_paused = true;
    m_next_set_at.reset();
  }
  m_set_decided = false;
  m_set_winner_port = 0;
  m_players_dirty = true;
  BroadcastKoth(true);
}

}  // namespace Sparking
