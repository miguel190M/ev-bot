import os

# Secrets / credentials (set as env vars or GitHub Actions secrets)
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Scan settings
REGION = os.environ.get("ODDS_REGION", "au")  # default region for most sports
DEFAULT_MARKET = os.environ.get("ODDS_MARKET", "h2h")  # default market for most sports

# Per-sport market overrides (default is h2h only).
SPORT_MARKET_OVERRIDES = {
    # TRIAL (from 2026-11-25): over/under on the four big sports Pinnacle prices
    # sharply and Sportsbet quotes. Soccer totals used to be pulled here, but
    # across 89 alerts it never produced a single one while doubling each
    # league's cost per pull, so soccer stays h2h-only. Each extra market costs
    # one credit per region per pull (2 for these, 3 for NBA). Judge it with
    # /breakdown market after a few weeks; delete these lines to turn it off.
    "basketball_nba": "h2h,totals,spreads",         # + handicap (spreads) from 2026-11-25: 3 regions x 3 markets = 9/pull
    "americanfootball_nfl": "h2h,totals,spreads",   # 2 regions x 3 markets = 6/pull
    "aussierules_afl": "h2h,totals",
    "rugbyleague_nrl": "h2h,totals",
    # 2026-12-01: spend the unused monthly credits (burn was ~330/day vs a 667/day
    # budget). NHL + college basketball totals, and soccer totals again (the earlier
    # soccer totals produced 0 alerts, so judge this with /breakdown market and
    # remove these lines if it still does). 2 regions x 2 markets = 4/pull.
    "icehockey_nhl": "h2h,totals",
    "basketball_ncaab": "h2h,totals",
    "soccer_epl": "h2h,totals",
    "soccer_spain_la_liga": "h2h,totals",
    "soccer_italy_serie_a": "h2h,totals",
    "soccer_germany_bundesliga": "h2h,totals",
    "soccer_uefa_champs_league": "h2h,totals",
    "soccer_uefa_europa_league": "h2h,totals",
    "soccer_france_ligue_one": "h2h,totals",
    "soccer_efl_champ": "h2h,totals",
    "soccer_england_league1": "h2h,totals",
    "soccer_netherlands_eredivisie": "h2h,totals",
    "soccer_usa_mls": "h2h,totals",
    "soccer_australia_aleague": "h2h,totals",
}


# Tennis tournaments are discovered each run (one sport key per tournament), so they get
# a prefix rule rather than an entry in SPORT_MARKET_OVERRIDES: head-to-head plus games
# totals and games handicaps (added 2026-12-07; 6 credits a pull instead of 2).
PREFIX_MARKET_OVERRIDES = {"tennis_": "h2h,totals,spreads"}


def get_markets_for_sport(sport_key: str) -> str:
    if sport_key in SPORT_MARKET_OVERRIDES:
        return SPORT_MARKET_OVERRIDES[sport_key]
    for prefix, markets in PREFIX_MARKET_OVERRIDES.items():
        if sport_key.startswith(prefix):
            return markets
    return DEFAULT_MARKET

# Extra regions per sport on top of the default (cost = markets x regions credits per pull).
SPORT_REGION_OVERRIDES = {
    # NFL/MLB/NHL dropped their 'us' region: Pinnacle is the reference now, so
    # the extra US books only cost a credit per pull (3 -> 2). NBA keeps it.
    "basketball_nba": "au,us",
}


# Sharp reference: Pinnacle (key "pinnacle") lives in The Odds API's "eu"
# region, which costs +1 credit per market on top of whatever regions are
# already pulled. Pinnacle runs a very low margin and moves on sharp money,
# so its de-vigged line is a far better fair-value estimate than the median
# of soft AU/US books (whose margins and favourite-longshot bias were
# producing phantom edges on long shots). When Pinnacle quotes an outcome
# its line is the fair price; otherwise the retail-consensus fallback is
# used. Set USE_SHARP_REFERENCE=0 to stop pulling the eu region (saves
# credits) and go back to consensus-only.
USE_SHARP_REFERENCE = os.environ.get("USE_SHARP_REFERENCE", "1").strip() not in ("0", "false", "False", "")
SHARP_REGION = "eu"
SHARP_REFERENCE_BOOKS = [b.strip() for b in os.environ.get("SHARP_REFERENCE_BOOKS", "pinnacle").split(",") if b.strip()]

# Cross-check: when the sharp book AND the soft-book median (>= MIN_BOOKS
# books) both price an outcome, and their fair probabilities differ by more
# than this many percent (relative), the two disagree - one is probably stale,
# or something real is going on. The bet is still evaluated, but against the
# LOWER of the two probabilities (the edge has to survive both), and the alert
# is flagged low-confidence with both numbers shown.
SHARP_DISAGREE_PCT = float(os.environ.get("SHARP_DISAGREE_PCT", "15"))

# Exchanges returned by the eu region. Their back prices carry no bookmaker
# margin (and betfair_ex_eu is the same exchange you bet on), so they must
# never feed the reference consensus.
REFERENCE_EXCLUDE_BOOKS = {"betfair_ex_eu", "betfair_ex_uk", "matchbook"}


def get_regions_for_sport(sport_key: str) -> str:
    regions = SPORT_REGION_OVERRIDES.get(sport_key, REGION)
    if USE_SHARP_REFERENCE and SHARP_REGION not in regions.split(","):
        regions = f"{regions},{SHARP_REGION}"
    return regions

# The minimum edge required to alert SCALES with the bettable book's price
# rather than being one flat number. Rationale: the reference consensus is
# a probability estimate with real uncertainty in it, and that uncertainty
# doesn't translate evenly into odds - a small error in estimated
# probability barely shifts the implied odds for a favorite, but the same
# error swings the implied odds much further at longer prices (since
# odds = 1/probability is a curve, not a straight line). A flat threshold
# is therefore easier to clear by estimation noise alone, not real edge,
# the longer the price gets. Linear fit: threshold = SLOPE * price +
# INTERCEPT. Defaults reproduce ~3% at odds of 2.0 (matching the old flat
# default at a "typical" price), ~5% at odds of 3, ~7% at odds of 4.
EV_THRESHOLD_SLOPE = float(os.environ.get("EV_THRESHOLD_SLOPE", "0.02"))
EV_THRESHOLD_INTERCEPT = float(os.environ.get("EV_THRESHOLD_INTERCEPT", "-0.01"))


def get_ev_threshold(price: float) -> float:
    return EV_THRESHOLD_SLOPE * price + EV_THRESHOLD_INTERCEPT

# Upper sanity cap on edge. Real, bettable edges against a multi-book
# consensus are almost never this large - anything above it is far more
# likely a stale price, a suspended market still showing old odds, or a
# data error than genuine value, so it's suppressed rather than alerted.
MAX_EV_PCT = float(os.environ.get("MAX_EV_PCT", "20"))

# Exception to the cap: a pick above MAX_EV_PCT whose price is at or below this
# still alerts, tagged "large_edge" with a warning, and is tracked separately
# (/breakdown flag, /record, /suppressed) so we can judge whether these are real.
# Short prices are where a 20%+ edge is least likely to be a longshot-bias
# artefact. 0 turns the exception off (everything above the cap is suppressed).
CAPPED_ALERT_MAX_PRICE = float(os.environ.get("CAPPED_ALERT_MAX_PRICE", "3.0"))

# Suggested stake on each alert: fractional Kelly on a SHRUNK edge. The edge the
# bot shows has run about 2-3x what the closing line later confirms (realised
# net CLV ~1.5-3% against ~6% alerted), so only EDGE_SHRINK of it is trusted.
# Kelly fraction = shrunk_edge / (net_price - 1); stake = BANKROLL * KELLY_FRACTION * that,
# capped at MAX_STAKE_PCT of bankroll, halved for large-edge (>cap) picks, rounded to
# the nearest $1 (min MIN_STAKE). BANKROLL is the money you are willing to have working
# in this bot - set it to your real figure (env var or edit here). 0 = no suggestion.
# BANKROLL is what you had on BANKROLL_AS_OF (Sydney date, YYYY-MM-DD); every bet settled
# on or after that date then adds its profit/loss, so stakes grow after wins and shrink
# after losses. It never drops below BANKROLL_FLOOR_PCT of the starting figure.
BANKROLL = float(os.environ.get("BANKROLL", "3000"))
BANKROLL_AS_OF = os.environ.get("BANKROLL_AS_OF", "2026-11-17")
BANKROLL_FLOOR_PCT = float(os.environ.get("BANKROLL_FLOOR_PCT", "25"))
_current_bankroll = None   # set each run from the bet ledger (see set_current_bankroll)


def bankroll_from_ledger(ledger: dict) -> float:
    """BANKROLL plus the profit/loss of bets settled on/after BANKROLL_AS_OF (UTC timestamps
    are compared on their date; a day's difference vs Sydney time is immaterial here)."""
    pnl = sum(b["profit"] for b in ledger.values()
              if b.get("status") in ("won", "lost", "void") and b.get("profit") is not None
              and (b.get("resolved_at") or "")[:10] >= BANKROLL_AS_OF)
    return max(BANKROLL * BANKROLL_FLOOR_PCT / 100, BANKROLL + pnl)


def set_current_bankroll(value: float | None) -> None:
    global _current_bankroll
    _current_bankroll = value


def current_bankroll() -> float:
    return BANKROLL if _current_bankroll is None else _current_bankroll
KELLY_FRACTION = float(os.environ.get("KELLY_FRACTION", "0.25"))
EDGE_SHRINK = float(os.environ.get("EDGE_SHRINK", "0.35"))
MAX_STAKE_PCT = float(os.environ.get("MAX_STAKE_PCT", "2"))
MIN_STAKE = float(os.environ.get("MIN_STAKE", "1"))
LARGE_EDGE_STAKE_FACTOR = float(os.environ.get("LARGE_EDGE_STAKE_FACTOR", "0.5"))


def suggested_stake(ev_pct: float, price: float, commission: float = 0.0, large_edge: bool = False) -> float:
    """Suggested stake in dollars (0 if staking is off or there is no edge)."""
    net = (price - 1) * (1 - commission)          # profit per $1 staked if it wins
    bankroll = current_bankroll()
    if BANKROLL <= 0 or bankroll <= 0 or net <= 0 or ev_pct <= 0:
        return 0.0
    full_kelly = (ev_pct / 100 * EDGE_SHRINK) / net
    stake = bankroll * KELLY_FRACTION * full_kelly
    if large_edge:
        stake *= LARGE_EDGE_STAKE_FACTOR
    stake = min(stake, bankroll * MAX_STAKE_PCT / 100)
    return float(max(MIN_STAKE, round(stake)))


# Betting both sides of a game: once you hold an open bet on one side of a
# market, +EV alerts on the OTHER side are dropped. The other side only alerts
# when it forms an arbitrage with what you hold (a guaranteed profit whichever
# side wins), with the stake that equalises the payout. Only 2-way markets can
# be arbed with two bets; the arb must lock in at least this % of total outlay
# (guaranteed profit / (what you hold + the hedge stake)), after commission.
# Smaller arbs do not alert - the other side then stays silent as usual.
# Cross-book arbitrage (two outcomes of one market, backed at two different bettable books, no bet held yet)
CROSS_ARB_MIN_PROFIT_PCT = float(os.environ.get("CROSS_ARB_MIN_PROFIT_PCT", "3"))   # locked profit, % of outlay, after commission
CROSS_ARB_OUTLAY = float(os.environ.get("CROSS_ARB_OUTLAY", "200"))                  # total $ both legs, used to size the stakes shown
ARB_MIN_PROFIT_PCT = float(os.environ.get("ARB_MIN_PROFIT_PCT", "5"))

# Closing-line capture for CLV: an open bet whose event starts within this
# many minutes gets a dedicated odds pull (if its sport wasn't already
# fetched this run) so a pre-kickoff fair price is always recorded. Must be
# comfortably longer than the 30-min cron interval, since GitHub Actions
# schedules can run 5-20 min late. Also runs inside the sleep window, but
# only when an open bet actually needs it.
CLV_CAPTURE_MINUTES = float(os.environ.get("CLV_CAPTURE_MINUTES", "45"))
MIN_BOOKS = int(os.environ.get("MIN_BOOKS", "3"))              # min bookmakers needed for retail-consensus fallback
MIN_EV_DELTA_TO_REALERT = float(os.environ.get("MIN_EV_DELTA_TO_REALERT", "1.0"))  # percentage points

# Only spend a credit on a sport's /odds endpoint if it has something
# starting within this many hours. Checking *whether* something's coming up
# uses the free /events endpoint, so this is what keeps credit usage low
# between game days instead of burning quota on sports with nothing on.
# This is the DENSE "near" window - checked every run, unchanged. See
# FAR_WINDOW_HOURS below for the sparser outer tier.
SCAN_WINDOW_HOURS = float(os.environ.get("SCAN_WINDOW_HOURS", "3"))

# Widens effective coverage without linearly multiplying credit cost: a
# sport with something between SCAN_WINDOW_HOURS and FAR_WINDOW_HOURS away
# only gets checked once every FAR_CHECK_INTERVAL_HOURS, not every run.
# Naively widening SCAN_WINDOW_HOURS to cover the same range would check
# every run for the whole span (4x the cost here); this tiered approach
# gets the same 12h of coverage for roughly 1.5x the cost of the 3h-only
# version, since the far zone only needs occasional checks to catch a
# mispriced line, not constant polling. See scheduling.scan_tier() and
# data/far_scan_state.json (tracks last far-zone check per sport).
FAR_WINDOW_HOURS = float(os.environ.get("FAR_WINDOW_HOURS", "12"))
FAR_CHECK_INTERVAL_HOURS = float(os.environ.get("FAR_CHECK_INTERVAL_HOURS", "4"))

# Where the alerts actually come from: boxing, MMA, cricket and tennis produce
# most alerts (boxing mostly 3-12h before the fight, i.e. the far zone), so
# those sports get a wider far window and much more frequent far checks.
NICHE_PREFIXES = ("boxing_", "mma_", "cricket_", "tennis_")
NICHE_FAR_WINDOW_HOURS = float(os.environ.get("NICHE_FAR_WINDOW_HOURS", "25"))
# 2026-12-08: 1h -> 0.5h (every scan). Boxing and cricket are where the edge is (boxing +17.6% ROI / +4.2%
# net CLV, cricket +42% / +3.8%) and burn was ~450/day against ~690/day available.
NICHE_FAR_INTERVAL_HOURS = float(os.environ.get("NICHE_FAR_INTERVAL_HOURS", "0.5"))

# Big, efficient markets rarely show edges and they vanish within minutes, so
# these sports are only re-pulled in the near zone every this-many minutes
# instead of every run. NBA is deliberately NOT here (full 30-minute cadence).
# A sport is never throttled while you hold an open bet on it that starts
# within SCAN_WINDOW_HOURS, so the closing line (CLV) is still captured.
THROTTLED_SPORTS = {
    "americanfootball_nfl", "baseball_mlb", "icehockey_nhl", "soccer_epl",
    "soccer_spain_la_liga", "soccer_italy_serie_a", "soccer_germany_bundesliga",
    "soccer_uefa_champs_league", "soccer_usa_mls",
    "soccer_efl_champ",   # lots of games a week; slowed like the other soccer leagues
    "soccer_uefa_europa_league", "soccer_france_ligue_one", "soccer_england_league1",
    "soccer_netherlands_eredivisie",   # added 2026-11-25 - slowed from the start to protect credits
    "americanfootball_ncaaf", "basketball_ncaab",   # trial sports: slowed after they pushed burn to ~480/day
}
THROTTLED_NEAR_INTERVAL_MINUTES = float(os.environ.get("THROTTLED_NEAR_INTERVAL_MINUTES", "120"))
# 2026-12-01: busier sports get a faster near-zone cadence (60 min instead of 120)
# to use spare credits and catch price moves sooner.
FAST_THROTTLE_MINUTES = float(os.environ.get("FAST_THROTTLE_MINUTES", "60"))
FAST_THROTTLED_SPORTS = {
    "americanfootball_nfl", "icehockey_nhl", "basketball_ncaab", "soccer_epl",
    "soccer_spain_la_liga", "soccer_italy_serie_a", "soccer_germany_bundesliga",
    "soccer_uefa_champs_league",
}

# Runs fire a few seconds apart from exactly 30/60/... minutes, so an interval
# check is allowed to be this many minutes early rather than slipping a whole run.
INTERVAL_SLACK_MINUTES = 5


def _is_niche(sport_key: str) -> bool:
    return sport_key.startswith(NICHE_PREFIXES)


def get_far_window_hours(sport_key: str) -> float:
    return max(FAR_WINDOW_HOURS, NICHE_FAR_WINDOW_HOURS) if _is_niche(sport_key) else FAR_WINDOW_HOURS


def get_far_interval_hours(sport_key: str) -> float:
    return min(FAR_CHECK_INTERVAL_HOURS, NICHE_FAR_INTERVAL_HOURS) if _is_niche(sport_key) else FAR_CHECK_INTERVAL_HOURS


def get_near_interval_minutes(sport_key: str) -> float:
    """0 = pull on every run."""
    if sport_key.startswith("tennis_"):
        return FAST_THROTTLE_MINUTES   # three markets per pull now, so every 60 min rather than every run
    if sport_key in FAST_THROTTLED_SPORTS:
        return FAST_THROTTLE_MINUTES
    return THROTTLED_NEAR_INTERVAL_MINUTES if sport_key in THROTTLED_SPORTS else 0.0

# Skip the run entirely (no credits spent, no Telegram polling) while inside
# this Sydney-local-time window - e.g. while you're asleep. Automatically
# tracks the AEST/AEDT daylight-saving switch since it's computed from the
# Australia/Sydney timezone each run, not a fixed UTC offset.
SLEEP_START_HOUR = int(os.environ.get("SLEEP_START_HOUR", "1"))   # inclusive
SLEEP_END_HOUR = int(os.environ.get("SLEEP_END_HOUR", "7"))       # exclusive

# Slow mode: between these Sydney-local times (inclusive; "YYYY-MM-DD" or "YYYY-MM-DD HH:MM") a full scan runs at most once per
# SLOW_MODE_INTERVAL_MINUTES, even though cron-job.org still triggers every 30 min (the in-between
# triggers just exit; closing-line capture still runs). Set SLOW_MODE_START="" to turn it off.
# Default: the Philippines trip, 22 Dec 2026 1pm - 12 Jan 2027 (Australian books geo-block overseas).
SLOW_MODE_START = os.environ.get("SLOW_MODE_START", "2026-12-22 13:00")
SLOW_MODE_END = os.environ.get("SLOW_MODE_END", "2027-01-12")
SLOW_MODE_INTERVAL_MINUTES = int(os.environ.get("SLOW_MODE_INTERVAL_MINUTES", "60"))
SLOW_MODE_FILE = os.environ.get("SLOW_MODE_FILE", "data/slow_mode.json")  # when the last full scan started

# Daily digest (see src/daily_digest.py): sent by the first run on or after
# this Sydney hour. Keep it outside the sleep window. The slate covers
# events starting in the next DAILY_SLATE_HOURS; only the top
# DAILY_SLATE_MAX by edge are listed (Telegram caps messages at 4096 chars).
DAILY_DIGEST_HOUR = int(os.environ.get("DAILY_DIGEST_HOUR", "9"))
DAILY_SLATE_HOURS = float(os.environ.get("DAILY_SLATE_HOURS", "24"))
DAILY_SLATE_MAX = int(os.environ.get("DAILY_SLATE_MAX", "8"))

# Bookmakers you can actually place bets through. Every other bookmaker
# returned by the API is used purely to build the fair-value consensus
# these get checked against - and is excluded from that consensus itself,
# so a book's own price is never compared to a "fair line" that already
# includes it. Already included in the region pulls at no extra API cost.
BETTABLE_BOOKS = [b.strip() for b in os.environ.get("BETTABLE_BOOKS", "betfair_ex_au,sportsbet,nextbet,tab").split(",")]

# NextBet bought PlayUp, and The Odds API has no "nextbet" book - only "playup".
# PlayUp prices are treated as NextBet prices: the feed key is renamed on the way
# in (see ev_calculator._extract_book_prices), so alerts, /bet logging and the
# ledger all say NextBet, and NextBet is excluded from the soft-book consensus.
# feed key -> (book key, display title)
BOOK_KEY_ALIASES = {"playup": ("nextbet", "NextBet")}

# Books you can say you placed a bet at: /bet <id> <stake> [@price] on <name>.
# NextBet prices come from the feed's "playup" book (see BOOK_KEY_ALIASES), and
# you can also take an alert from another book at NextBet and log it as placed
# there (own price, no commission). name -> (book key, title).
PLACEABLE_BOOKS = {
    "nextbet": ("nextbet", "NextBet"), "next.bet": ("nextbet", "NextBet"), "next": ("nextbet", "NextBet"),
    "nb": ("nextbet", "NextBet"), "playup": ("nextbet", "NextBet"),
    "sportsbet": ("sportsbet", "SportsBet"), "sb": ("sportsbet", "SportsBet"),
    "betfair": ("betfair_ex_au", "Betfair"), "bf": ("betfair_ex_au", "Betfair"),
    "tab": ("tab", "TAB"),
}

# Betfair Exchange charges commission on NET WINNINGS only (never on a
# loss, and never on Sportsbet - its margin is already baked into the
# quoted price with no extra fee stacked on top). These are current 2026
# Betfair AU Market Base Rates. NRL specifically carries a much higher rate
# than every other sport here, so it needs its own entry rather than one
# flat default - a bet that looks like a solid edge before commission can
# be barely breakeven after it once NRL's 10% is applied.
COMMISSION_BOOKS = {"betfair_ex_au"}
SPORT_COMMISSION_RATES = {
    "rugbyleague_nrl": 0.10,
}
# 2026-12-03: the November Betfair statement shows ~6% up to 8 Nov but ~3% (2.94-3.06%)
# on every winning market from 18 Nov, so the default is 3%. If Betfair puts the
# rate back up, set BETFAIR_COMMISSION_DEFAULT=0.06. NRL keeps its own 10% rate
# (not checked against a statement). Already-logged bets keep the rate they were logged with.
DEFAULT_COMMISSION_RATE = float(os.environ.get("BETFAIR_COMMISSION_DEFAULT", "0.03"))


def get_commission_rate(book_key: str, sport_key: str) -> float:
    """0.0 for any book that doesn't charge commission at all (e.g. Sportsbet)."""
    if book_key not in COMMISSION_BOOKS:
        return 0.0
    return SPORT_COMMISSION_RATES.get(sport_key, DEFAULT_COMMISSION_RATE)

FIXED_SPORTS = [
    "basketball_nba",
    "americanfootball_nfl",
    "baseball_mlb",
    "aussierules_afl",
    "rugbyleague_nrl",
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "icehockey_nhl",
    "soccer_uefa_champs_league",
    "soccer_germany_bundesliga",
    "soccer_australia_aleague",
    "mma_mixed_martial_arts",
    "boxing_boxing",
    "cricket_big_bash",   # Big Bash League (Dec-Jan); other cricket comps are auto-discovered
    "americanfootball_ncaaf",   # trial: college sports, thin/soft lines, many games per pull
    "basketball_ncaab",
    "soccer_usa_mls",
    "basketball_nbl",   # Australian NBL (Oct-Mar); local market, scanned every run
    "basketball_euroleague",   # Pinnacle prices it sharply; plays midweek when NBA/AFL are quiet
    "soccer_efl_champ",        # English Championship - softer AU lines than the EPL
    "soccer_uefa_europa_league",     # midweek, same market type as the Champions League
    "soccer_france_ligue_one",
    "soccer_england_league1",        # soft AU lines, many games, like the Championship
    "soccer_netherlands_eredivisie",
]

# Sport groups (as listed by The Odds API /sports) whose in-season competitions
# are discovered each run instead of hard-coded: tennis (one key per
# tournament) and cricket (one key per competition: tests, ODIs, T20s, BBL...).
DISCOVERED_GROUPS = ("Tennis", "Cricket", "Rugby Union")   # rugby union: Tests, Super Rugby etc. as they come into season

# Sports whose results can't be read automatically from the Odds API scores
# endpoint (no scores for combat sports; cricket scores are "250/6", not a
# plain number). Bets on these stay "open" until settled by hand, and the bot
# must not keep paying 2 credits per run to re-fetch scores that can't resolve.
NO_AUTO_SCORE_PREFIXES = ("mma_", "boxing_", "cricket_")

def needs_manual_settle(bet: dict) -> bool:
    """Bets the bot can't score from the scores endpoint: combat sports and cricket, plus
    tennis games totals/handicaps (the feed gives sets, not games)."""
    sport = bet.get("sport_key", "")
    if sport.startswith(NO_AUTO_SCORE_PREFIXES):
        return True
    return sport.startswith("tennis_") and bet.get("market_key", "h2h") in ("totals", "spreads")


# How long after kickoff a still-open bet on a no-auto-score sport is listed in
# the daily report as "awaiting settlement" (reply /settle <id> won|lost|void).
SETTLE_PROMPT_HOURS = 6
SETTLE_PROMPT_HOURS_TEST_CRICKET = 72

# Once you've logged a bet (/bet), don't alert or list the same pick again.
#   "outcome" (default): same event + market + outcome, at any bookmaker
#   "book": only the same bookmaker (a better price elsewhere can still alert)
#   "off": never suppress
DEDUPE_LOGGED_BETS = os.environ.get("DEDUPE_LOGGED_BETS", "outcome").strip().lower()

STATE_FILE = os.environ.get("STATE_FILE", "data/state.json")
ODDS_API_BASE = "https://api.the-odds-api.com/v4"

# Credit-health alerts (see src/health.py). A failed paid /odds pull is
# otherwise silent (it only prints to the Actions log), so the bot can sit
# blind for days. Telegram warns when pulls fail, repeats at most every
# HEALTH_REALERT_HOURS, and says when they recover. Low-credit warnings fire
# once as the balance first falls below each level, and re-arm after the
# balance climbs back above HEALTH_LOW_CREDIT_REARM (i.e. after a reset or
# top-up).
HEALTH_STATE_FILE = os.environ.get("HEALTH_STATE_FILE", "data/health_state.json")
HEALTH_REALERT_HOURS = float(os.environ.get("HEALTH_REALERT_HOURS", "6"))
HEALTH_LOW_CREDIT_LEVELS = [2000, 500]
HEALTH_LOW_CREDIT_REARM = 5000

# How each reference book's margin is removed before building the consensus.
# "shin" (default) and "power" take proportionally MORE margin off long shots
# than favourites, correcting the favourite-longshot bias (shin is the standard
# published method; power is the most aggressive). "multiplicative" is the old
# behaviour (scale every outcome equally), which overstated long shots' true
# probability and so flagged long-priced Betfair/Sportsbet lines as value far
# too often. Set DEVIG_METHOD=multiplicative to revert.
DEVIG_METHOD = os.environ.get("DEVIG_METHOD", "shin").strip().lower()

# Edge threshold for bets priced against the SHARP book (Pinnacle). The scaling
# threshold above (2% x price - 1%) was built for the noisy soft-book
# consensus; against Pinnacle's much tighter line it asked for e.g. +16% over
# fair at odds of 5, so almost nothing could clear. Pinnacle-anchored bets use
# a flat net-of-commission edge instead: SHARP_EV_BASE_PCT, plus an optional
# SHARP_EV_SLOPE x (price - 3) for long prices (0 = flat). The retail-consensus
# fallback keeps the scaling threshold.
SHARP_EV_BASE_PCT = float(os.environ.get("SHARP_EV_BASE_PCT", "3"))
SHARP_EV_SLOPE = float(os.environ.get("SHARP_EV_SLOPE", "0"))
# Price-scaled version of the above, as "price:edge%" points joined by commas,
# linearly interpolated: short prices (where Pinnacle is very accurate) need a
# smaller edge, longshots (where a small edge is mostly noise) need a bigger one.
# Below the first point it is flat; above the last it keeps the last segment's
# slope, capped at SHARP_EV_CURVE_MAX_PCT. "" = use the flat base/slope above.
# 2026-12-10: 1.5:1.5 -> 1.5:2.5. Under-2.0 bets alerted at <3% edge had net CLV +0.3% +/- 0.6 (n=29)
# vs +3.2% +/- 0.8 (n=30) at 3-5%, so the bottom of the curve was only buying noise. Revisit at ~280 CLV bets.
SHARP_EV_CURVE = os.environ.get("SHARP_EV_CURVE", "1.5:2.5,3:3,10:8").strip()
SHARP_EV_CURVE_MAX_PCT = float(os.environ.get("SHARP_EV_CURVE_MAX_PCT", "15"))

# Rolling per-run scan stats used for the daily digest's "closest call" line.
SCAN_STATS_FILE = os.environ.get("SCAN_STATS_FILE", "data/scan_stats.json")
# Which bookmakers quote which markets in the feed (cumulative; read with /books)
COVERAGE_FILE = os.environ.get("COVERAGE_FILE", "data/book_coverage.json")
# Price quality of each AU bookmaker vs Pinnacle's fair line, cumulative (/bookquality)
QUALITY_FILE = os.environ.get("QUALITY_FILE", "data/book_quality.json")
# Minutes before start for the one "reprice?" reminder on a still-unmatched Betfair offer (comma-separate for several) (src/offers.py).
OFFER_REMIND_MINUTES = [int(x) for x in os.environ.get("OFFER_REMIND_MINUTES", "40").split(",") if x.strip()]
OFFERS_FILE = os.environ.get("OFFERS_FILE", "data/offers.json")   # Betfair offers waiting to match (src/offers.py)
CLOSING_LINES_FILE = os.environ.get("CLOSING_LINES_FILE", "data/closing_lines.json")   # last pre-kickoff fair odds, for CLV on late-logged bets
# Latest h2h prices for NextBet/SportsBet/Betfair/Pinnacle, to compare with the real apps (/quotes)
QUOTES_FILE = os.environ.get("QUOTES_FILE", "data/quotes.json")
# Picks suppressed by the MAX_EV_PCT cap (so /suppressed can show them), pruned after 48h
SUPPRESSED_FILE = os.environ.get("SUPPRESSED_FILE", "data/suppressed_picks.json")
# Bets from before Pinnacle became the reference line (go-live 2026-10-12 14:34 Sydney)
# came from a different model (soft-book consensus only). They are moved out of the
# live ledger into data/bets_archive_pre_pinnacle.json, so every stat/report covers
# the current model only.
PINNACLE_ERA_START = os.environ.get("PINNACLE_ERA_START", "2026-10-12T03:34:36Z")


def get_edge_threshold(price: float, anchor: str) -> float:
    """Minimum EV (as a fraction) to alert, given where the fair price came from."""
    if anchor == "retail_consensus":
        return get_ev_threshold(price)
    if SHARP_EV_CURVE:
        return _curve_threshold(price)
    return SHARP_EV_BASE_PCT / 100 + SHARP_EV_SLOPE * max(0.0, price - 3.0)


def _curve_threshold(price: float) -> float:
    pts = sorted((float(a), float(b)) for a, b in (p.split(":") for p in SHARP_EV_CURVE.split(",")))
    if price <= pts[0][0] or len(pts) == 1:
        return pts[0][1] / 100
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if price <= x1:
            return (y0 + (y1 - y0) * (price - x0) / (x1 - x0)) / 100
    (x0, y0), (x1, y1) = pts[-2], pts[-1]                      # beyond the last point: keep climbing, capped
    return min(SHARP_EV_CURVE_MAX_PCT, y1 + (y1 - y0) / (x1 - x0) * (price - x1)) / 100
