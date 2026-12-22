package psynet

import (
	"context"
	"fmt"
	"math"
	"strings"

	"github.com/dank/rlapi"
)

// PsyNetClient abstracts real PsyNet queries so queue, cache, and circuit breaker
// logic can be tested thoroughly with a mock client.
type PsyNetClient interface {
	GetPlayerSkill(ctx context.Context, platform rlapi.Platform, playerID string) (*PlayerSkillResult, error)
	Close() error
}

// PlaylistSkill is a clean, overlay-friendly view of a single rlapi.Skill entry.
type PlaylistSkill struct {
	PlaylistID             int     `json:"playlist_id"`
	PlaylistName           string  `json:"playlist_name"`
	SkillRating            int     `json:"skill_rating"`
	RawMMR                 float64 `json:"raw_mmr"`
	Mu                     float64 `json:"mu"`
	Sigma                  float64 `json:"sigma"`
	Tier                   int     `json:"tier"`
	TierName               string  `json:"tier_name"`
	Division               int     `json:"division"`
	DivisionDisplay        int     `json:"division_display"`
	WinStreak              int     `json:"win_streak"`
	MatchesPlayed          int     `json:"matches_played"`
	PlacementMatchesPlayed int     `json:"placement_matches_played"`
}

// RewardLevels represents Rocket League seasonal reward progress.
type RewardLevels struct {
	SeasonLevel     int `json:"season_level"`
	SeasonLevelWins int `json:"season_level_wins"`
}

// PlayerSkillResult is the normalized MMR payload returned by PsyNetClient.
type PlayerSkillResult struct {
	Platform       string          `json:"platform"`
	PlayerID       string          `json:"player_id"`
	PsyNetPlayerID string          `json:"psynet_player_id"`
	Playlists      []PlaylistSkill `json:"playlists"`
	RewardLevels   RewardLevels    `json:"reward_levels"`
}

// Clone returns a deep copy safe to hand out from an in-memory cache.
func (r *PlayerSkillResult) Clone() *PlayerSkillResult {
	if r == nil {
		return nil
	}
	cp := *r
	if r.Playlists != nil {
		cp.Playlists = make([]PlaylistSkill, len(r.Playlists))
		copy(cp.Playlists, r.Playlists)
	}
	return &cp
}

// NormalizePlatform maps user-supplied platform strings onto exact rlapi.Platform values.
func NormalizePlatform(raw string) (rlapi.Platform, error) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "epic", "egs":
		return rlapi.PlatformEpic, nil
	case "steam":
		return rlapi.PlatformSteam, nil
	case "ps4", "ps5", "psn", "playstation":
		return rlapi.PlatformPS4, nil
	case "xbox", "xboxone", "xbl":
		return rlapi.PlatformXbox, nil
	case "switch", "nintendo":
		return rlapi.PlatformSwitch, nil
	default:
		return "", fmt.Errorf("unsupported platform %q (supported: epic, steam, ps4, ps5, psn, xbox, switch)", raw)
	}
}

// SkillRatingFromMMR converts Rocket League's raw PsyNet MMR/Mu scale into the
// standard Skill Rating shown by BakkesMod, Tracker Network, and RocketStats.
func SkillRatingFromMMR(rawMMR float64) int {
	return int(math.Round(rawMMR*20.0 + 100.0))
}

// PlaylistName returns a readable name for common Rocket League playlist IDs.
func PlaylistName(id int) string {
	switch id {
	case 0:
		return "Casual"
	case 10:
		return "Ranked Duel (1v1)"
	case 11:
		return "Ranked Doubles (2v2)"
	case 13:
		return "Ranked Standard (3v3)"
	case 27:
		return "Hoops"
	case 28:
		return "Rumble"
	case 29:
		return "Dropshot"
	case 30:
		return "Snow Day"
	case 34:
		return "Tournaments"
	case 61:
		return "Ranked Quads (4v4)"
	case 63:
		return "Ranked Heatseeker"
	default:
		return fmt.Sprintf("Playlist %d", id)
	}
}

// TierName maps Rocket League competitive tier numbers (0..22) to rank names.
func TierName(tier int) string {
	names := []string{
		"Unranked",
		"Bronze I", "Bronze II", "Bronze III",
		"Silver I", "Silver II", "Silver III",
		"Gold I", "Gold II", "Gold III",
		"Platinum I", "Platinum II", "Platinum III",
		"Diamond I", "Diamond II", "Diamond III",
		"Champion I", "Champion II", "Champion III",
		"Grand Champion I", "Grand Champion II", "Grand Champion III",
		"Supersonic Legend",
	}
	if tier >= 0 && tier < len(names) {
		return names[tier]
	}
	return fmt.Sprintf("Tier %d", tier)
}

// DivisionDisplay converts PsyNet's 0-based division index (0..3) into 1..4.
// Unranked (0) and Supersonic Legend (22) have no divisions, so 0 is returned.
func DivisionDisplay(tier, division int) int {
	if tier <= 0 || tier >= 22 {
		return 0
	}
	if division < 0 {
		return 0
	}
	return division + 1
}

// FromRLAPISkillResponse transforms rlapi's raw GetPlayerSkillResponse into PlayerSkillResult.
func FromRLAPISkillResponse(platform rlapi.Platform, playerID string, resp *rlapi.GetPlayerSkillResponse) *PlayerSkillResult {
	psynetID := rlapi.NewPlayerID(platform, playerID)
	out := &PlayerSkillResult{
		Platform:       string(platform),
		PlayerID:       playerID,
		PsyNetPlayerID: psynetID.String(),
		Playlists:      make([]PlaylistSkill, 0, len(resp.Skills)),
		RewardLevels: RewardLevels{
			SeasonLevel:     resp.RewardLevels.SeasonLevel,
			SeasonLevelWins: resp.RewardLevels.SeasonLevelWins,
		},
	}

	for _, s := range resp.Skills {
		out.Playlists = append(out.Playlists, PlaylistSkill{
			PlaylistID:             s.Playlist,
			PlaylistName:           PlaylistName(s.Playlist),
			SkillRating:            SkillRatingFromMMR(s.MMR),
			RawMMR:                 s.MMR,
			Mu:                     s.Mu,
			Sigma:                  s.Sigma,
			Tier:                   s.Tier,
			TierName:               TierName(s.Tier),
			Division:               s.Division,
			DivisionDisplay:        DivisionDisplay(s.Tier, s.Division),
			WinStreak:              s.WinStreak,
			MatchesPlayed:          s.MatchesPlayed,
			PlacementMatchesPlayed: s.PlacementMatchesPlayed,
		})
	}

	return out
}
