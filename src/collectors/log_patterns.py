"""Isolated Regex patterns for parsing Rocket League's Launch.log.

Keep all patch-sensitive log regular expressions in this module so that if a
future Rocket League update tweaks log formatting, only these patterns need
adjustment. Run the app with `--debug-log` to inspect live skill/matchmaking
lines from your current game version.
"""

from __future__ import annotations

import re

# Standard Rocket League MMR conversion from TrueSkill Mu.
MU_TO_MMR_SCALE = 20.0
MU_TO_MMR_OFFSET = 100.0


def mu_to_mmr(mu: float) -> int:
    """Convert Rocket League's TrueSkill Mu value to displayed MMR."""
    return round(mu * MU_TO_MMR_SCALE + MU_TO_MMR_OFFSET)


# Keywords used by `--debug-log` to echo relevant lines from Launch.log.
DEBUG_LOG_KEYWORDS: tuple[str, ...] = (
    "partyleadermmr",
    "startmatchmaking",
    "skill",
    "mmr",
    "mu=",
    "mu:",
    '"mu"',
    "playlist",
    "matchmaking",
    "psynet",
    "onlinegameskill",
    "party:",
)

# 0) Current Rocket League patch format (2025/2026+):
#    [0031.84] Matchmaking: Pre-divide PartyLeaderMMR: 71.7221
#    [0031.84] Matchmaking: Post-divide PartyLeaderMMR: 71.7221
#    [0031.84] Matchmaking: PartyLeaderTier=(19)
#    [0031.84] Matchmaking: StartMatchmaking at ... for playlists 11 on game server ...
#    Note: PartyLeaderMMR is logged as TrueSkill Mu (~71.72 -> round(71.72*20+100)=1534 MMR).
PARTY_LEADER_MMR_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Matchmaking:\s*Pre-divide\s+PartyLeaderMMR:\s*(?P<mu>-?\d+(?:\.\d+)?)
    """
)

START_MATCHMAKING_PLAYLISTS_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    StartMatchmaking\b.*?\bfor\s+playlists\s+(?P<playlists>\d+(?:\s*,\s*\d+)*)
    """
)

MATCHMAKING_START_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Matchmaking:\s*(?:StartMatchmaking\b|Creating\s+RPC_StartMatchmaking)
    """
)

MATCHMAKING_CANCEL_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:OnlineGameMatchmaking_X_\d+::Searching\.Cancel\(\)|(?:Player)?CancelMatchmaking|StopMatchmaking)
    """
)

# 1) Lines that contain both Playlist and Mu (and optional Sigma), e.g.:
#    [0124.12] OnlineGameSkill: UpdateSkill Playlist=11 Mu=75.7500 Sigma=2.5000
#    [0124.12] PsyNet: Skill PlaylistId: 13, Mu: 74.20, Sigma: 2.50
#    {"Playlist": 11, "Mu": 75.75, "Sigma": 2.5}
SKILL_MU_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"""(?ix)
        (?:playlist(?:id)?)\s*["']?\s*[:=]\s*\(?(?P<playlist>\d+)\)?
        .*?
        (?:skill)?mu\s*["']?\s*[:=]\s*\(?(?P<mu>-?\d+(?:\.\d+)?)\)?
        (?:.*?sigma\s*["']?\s*[:=]\s*\(?(?P<sigma>\d+(?:\.\d+)?)\)?)?
        """
    ),
    re.compile(
        r"""(?ix)
        (?:skill)?mu\s*["']?\s*[:=]\s*\(?(?P<mu>-?\d+(?:\.\d+)?)\)?
        (?:.*?sigma\s*["']?\s*[:=]\s*\(?(?P<sigma>\d+(?:\.\d+)?)\)?)?
        .*?
        (?:playlist(?:id)?)\s*["']?\s*[:=]\s*\(?(?P<playlist>\d+)\)?
        """
    ),
)

# 2) Lines that report an already-computed MMR alongside a Playlist, e.g.:
#    [0240.10] OnlineGameSkill: Playlist=11 NewMMR=1633
#    [0240.10] Skill: PlaylistId=13 MMR=1588
SKILL_DIRECT_MMR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"""(?ix)
        (?:playlist(?:id)?)\s*["']?\s*[:=]\s*\(?(?P<playlist>\d+)\)?
        .*?
        (?:new_?mmr|mmr|skillrating)\s*["']?\s*[:=]\s*\(?(?P<mmr>-?\d+(?:\.\d+)?)\)?
        """
    ),
    re.compile(
        r"""(?ix)
        (?:new_?mmr|mmr|skillrating)\s*["']?\s*[:=]\s*\(?(?P<mmr>-?\d+(?:\.\d+)?)\)?
        .*?
        (?:playlist(?:id)?)\s*["']?\s*[:=]\s*\(?(?P<playlist>\d+)\)?
        """
    ),
)

# 3) Fallback Mu-only line (uses most recent playlist context from matchmaking logs).
MU_ONLY_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    \b(?:skill)?mu\s*["']?\s*[:=]\s*\(?(?P<mu>-?\d+(?:\.\d+)?)\)?
    (?:.*?sigma\s*["']?\s*[:=]\s*\(?(?P<sigma>\d+(?:\.\d+)?)\)?)?
    """
)

# 4) Playlist context lines (matchmaking / lobby / join / rich presence), e.g.:
#    [0031.83] Online: TryToPlayOnlineWithAntiCheat ControllerID=(-1) PlaylistId=(11)
#    [0100.05] Matchmaking: StartSearch Playlist=11
#    [0380.81] DevOnline: Set rich presence to: Doubles in AquaDome 0:09 (0 - 3) data: Playlist-11
PLAYLIST_CONTEXT_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:playlist(?:id)?)\s*["']?\s*(?:[:=]\s*\(?|-)(?P<playlist>\d+)\)?
    """
)

# 5) Live Rich Presence score fallback:
#    In-match (with clock):
#      [0380.81] DevOnline: Set rich presence to: Doubles in AquaDome 0:09 (0 - 3) data: Playlist-11
#    Post-match final (no clock):
#      [1416.07] DevOnline: Set rich presence to: Doubles in DFH Stadium (Day) (4 - 0) data: Playlist-11
RICH_PRESENCE_IN_MATCH_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Set\s+rich\s+presence\s+to:.*?\b(?P<clock_min>\d+):(?P<clock_sec>\d+)\s+\((?P<score_for>\d+)\s*-\s*(?P<score_against>\d+)\)\s+data:\s*Playlist-(?P<playlist>\d+)
    """
)

RICH_PRESENCE_SCORE_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Set\s+rich\s+presence\s+to:.*?\((?P<score_for>\d+)\s*-\s*(?P<score_against>\d+)\)\s+data:\s*Playlist-(?P<playlist>\d+)
    """
)

RICH_PRESENCE_MENU_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Set\s+rich\s+presence\s+to:\s*(?:Main\s+Menu|In\s+Training)\b
    """
)

# 6) Ranked match lifecycle lines (guarantees early forfeits / instant leaves are never missed):
RESERVATION_JOIN_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:CheckReservation:|JoinGame:\s*StartJoin).*?Playlist=(?P<playlist>\d+).*?ReservationID="(?P<res_id>[^"]+)"
    """
)

MATCH_ENDED_LOG_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:Party:\s*Ranked\s+Game\s+Finished|ScriptLog:\s*Match\s+Ended\b)
    """
)

MATCH_CANCELLED_LOG_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:
        Not\s*Enough\s*Players
        | Match\s*Cancel(?:l)?ed
        | GameEvent_.*CancelMatch
        | \bCancelMatch\b
    )
    """
)

EARLY_LEAVE_DISCONNECT_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:RankedReconnectSave_TA_\d+\.ClearRankedReconnect\(\)|Browse:\s*MENU_Main_p\b)
    """
)

# Local Main Menu map load (excludes `Browse: <ip>:<port>/MENU_Main_p` when connecting to a server).
LOCAL_MENU_LOAD_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    (?:DevNet:\s*Browse|Log:\s*LoadMap):\s*MENU_Main_p\b
    """
)

REWARD_MATCH_ID_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    in\s+match\s+with\s+ID\s*=\s*(?P<match_id>[A-Za-z0-9_-]+)
    """
)

# 7) Local player display name auto-detected on Rocket League boot (Steam & Epic):
#    [0008.51] DevOnline: Logged in as 'AlexBalastegui'
#    [0009.80] Party: HandleLocalPlayerLoginStatusChanged PlayerName=AlexBalastegui PlayerID=... IsPrimary=True
#    [0111.33] DevNet: Browse: 13.38.52.209:9042/MENU_Main_p?Name=AlexBalastegui
LOCAL_PLAYER_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""(?ix)DevOnline:\s*Logged\s+in\s+as\s+'(?P<name>[^'\r\n]+)'"""),
    re.compile(
        r"""(?ix)
        Party:\s*HandleLocalPlayerLoginStatusChanged\s+
        PlayerName=(?P<name>.+?)\s+PlayerID=.*?\bIsPrimary=True\b
        """
    ),
    re.compile(
        r"""(?ix)
        DevNet:\s*(?:URL:\s*Adding\s+default\s+option\s+|Browse:\s*[^\s\r\n]*?\?)Name=(?P<name>[^\s\r\n?]+)
        """
    ),
)

# 8) Local player platform + account ID auto-detected on Rocket League boot (Steam / Epic):
#    [0009.29] AuthPsyNetCritical: Requesting auth ticket from platform for 'Steam|76561199047811285|0'
#    [0009.29] Party: HandleLocalPlayerLoginStatusChanged PlayerName=AlexBalastegui PlayerID=Steam|76561199047811285|0 ... IsPrimary=True
#    [0012.97] AuthPsyNetCritical: Primary player ID? 'Steam|76561199047811285|0' Logging In PlayerID '76561199047811285'
#    [0013.83] SettingsExport: CreateSnapshot Metadata {"userId":"Steam|76561199047811285|0",...}
LOCAL_PLAYER_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"""(?ix)
        Requesting\s+auth\s+ticket\s+from\s+platform\s+for\s+
        '(?P<platform>Steam|Epic|PS4|XboxOne|Switch)\|(?P<player_id>[A-Za-z0-9_-]+)\|\d+'
        """
    ),
    re.compile(
        r"""(?ix)
        Primary\s+player\s+ID\?\s*
        '(?P<platform>Steam|Epic|PS4|XboxOne|Switch)\|(?P<player_id>[A-Za-z0-9_-]+)\|\d+'
        """
    ),
    re.compile(
        r"""(?ix)
        Party:\s*HandleLocalPlayerLoginStatusChanged\s+.*?
        PlayerID=(?P<platform>Steam|Epic|PS4|XboxOne|Switch)\|(?P<player_id>[A-Za-z0-9_-]+)\|\d+
        .*?\bIsPrimary=True\b
        """
    ),
    re.compile(
        r"""(?ix)
        "userId"\s*:\s*"(?P<platform>Steam|Epic|PS4|XboxOne|Switch)\|(?P<player_id>[A-Za-z0-9_-]+)\|\d+"
        """
    ),
)

# Fallback for Epic-only logs where only EpicAccountId=<32-hex> appears:
#    [0013.50] Log: [HandleVoiceModerationAgreementCallback] EpicAccountId=82bb4d471e9a4c5d850da0dad8fb7006
LOCAL_EPIC_ACCOUNT_ID_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)\bEpicAccountId=(?P<player_id>[0-9a-f]{32})\b"""
)

# 9) Party membership & party leader lifecycle (EAC-safe, Launch.log only):
#    [0009.29] Party: HandleLocalPlayerLoginStatusChanged PlayerName=... IsPrimary=True IsInParty=False
#    [0017.12] Party: OnPartyCreated bWasSuccessful=(True) InPartyId:'PsyNet-eVaDSmGf'
#    [0017.12] Party: HandleJoinLobby bWasSuccessful=(True) LobbyUID:'PsyNet-eVaDSmGf'
#    [0101.14] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-eVaDSmGf Members=2 MemberIndex=1 MemberID=...
#    [0101.14] Party: ServerSetPartyLeader PlayerID=... OldPartyLeader=... NewPartyLeader=Steam|...|0
#    [3571.46] Party: Back down to one player, start party timeout
#    [0117.06] Matchmaking: ... Party.GetOrderedPartyMemberIDs().Length=(2)
PARTY_LOGIN_STATUS_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party:\s*HandleLocalPlayerLoginStatusChanged\s+.*?
    \bIsPrimary=True\b.*?\bIsInParty=(?P<in_party>True|False)\b
    """
)

PARTY_CREATED_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party:\s*OnPartyCreated\s+bWasSuccessful=\(True\)\s+InPartyId:'(?P<lobby_uid>[^'\r\n]+)'
    """
)

PARTY_JOIN_LOBBY_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party:\s*HandleJoinLobby\s+bWasSuccessful=\(True\)\s+LobbyUID:'(?P<lobby_uid>[^'\r\n]+)'
    """
)

PARTY_MEMBER_STATUS_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party:\s*HandleLobbyMemberStatusUpdate\b.*?
    \bMembers=(?P<members>\d+)
    (?:.*?\bStatus=(?P<status>[A-Za-z0-9_]+))?
    """
)

PARTY_LEADER_SET_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party:\s*(?:Server|Client|Handle)?(?:Set)?PartyLeader(?:Changed)?\b.*?
    \bNewPartyLeader=(?P<platform>Steam|Epic|PS4|XboxOne|Switch)\|(?P<player_id>[A-Za-z0-9_-]+)\|\d+
    """
)

PARTY_EXITED_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party:\s*(?:
        Back\s+down\s+to\s+one\s+player
        | (?:On|Handle)?(?:LeaveLobby|LeaveParty|DestroyParty|LobbyDestroyed|PartyDestroyed|KickedFromParty|PartyTimeout)\b
    )
    """
)

MATCHMAKING_PARTY_SIZE_PATTERN: re.Pattern[str] = re.compile(
    r"""(?ix)
    Party\.GetOrderedPartyMemberIDs\(\)\.Length=\((?P<members>\d+)\)
    """
)
