# Sonora Development Log — Section 3.5: Friends, Profiles, Privacy & Weekly Leaderboards (with the Friday Always-Legendary Prize)

## 3.5 Planning and decomposing the social layer

With the rarity system working off in-app owner counts and album totals populating properly from Spotify, the next big chunk of Sonora was making the app actually social. Up until this point `/leaderboard/` was still just a blank heading and there was no way to find other people on Sonora, edit your own profile, or compete with friends.

Going back to the decomposition approach from section 2.0, trying to jam profiles, privacy toggles, friend requests, weekly leaderboards, and the Friday reward into one giant route would have turned into a mess very quickly. Instead I split this phase into four smaller pieces that sit on top of each other:

1. **Simple editable profiles & privacy controls** — letting each user edit a custom searchable `@username`, a short bio, their favourite artist, and a Public / Private toggle that decides whether they show up in friends search (and whether strangers can open their profile).
2. **Friends search & friend requests** — searching public users by username or Spotify display name, sending requests, accepting/declining/cancelling them, and removing friends.
3. **Friends leaderboards** — summing up every song a user reveals from their daily pool across the week so daily progress actually adds up, ranking the user against their friends with proper tiebreaking, and showing Spotify usernames, profile pictures, ranks, and today/weekly scores.
4. **The Friday Always-Legendary prize** — every Friday, whoever is sitting at `#1` on their friends leaderboard unlocks a song from their Friday daily pool that is locked as **ALWAYS LEGENDARY** forever, no matter how many other users on Sonora collect that same song.

I also pulled the core friend, leaderboard, and Friday prize logic out into its own helper file (`app/social.py`) instead of dumping all the SQL queries directly inside the Flask route files. That kept `friends.py`, `profile.py`, and `leaderboard.py` focused purely on HTTP requests, validation, and redirects, and made unit testing the ranking and prize rules much easier.

---

## 3.5.1 Updating the database schema (and hitting the SQLite migration snag)

First I added the new columns and tables in `app/models.py`:

- On **`User`**:
  - `username` (`db.String(40)`, unique, nullable) — optional custom search handle
  - `bio` (`db.String(200)`, default `''`) — short profile bio
  - `favorite_artist` (`db.String(100)`, default `''`) — simple favourite artist tag
  - `is_public` (`db.Boolean`, default `True`, not null) — Public vs Private visibility toggle
- On **`UserInventory`**:
  - `is_permanent_legendary` (`db.Boolean`, default `False`, not null) — marks Friday prize songs so the rarity sync never downgrades them
- New **`Friendship`** table:
  - `id`, `requester_id`, `addressee_id`, `status` (`'pending'` or `'accepted'`), `created_at`, `accepted_at`
  - `UniqueConstraint('requester_id', 'addressee_id', name='uq_friendship_pair')` to prevent duplicate rows at the database level
- New **`FridayPrize`** table:
  - `id`, `user_id`, `spotify_song_id`, `prize_date`, `claimed_at`
  - `UniqueConstraint('user_id', 'prize_date', name='uq_friday_prize_user_date')` so it is literally impossible to claim two Friday prizes on the same Friday

### What went wrong here: `db.create_all()` on an existing database

Because `instance/sonora.db` already existed from earlier testing (with real Spotify accounts and 58 collected songs in `user_inventory`), simply adding columns to `models.py` and relying on `db.create_all()` in `app/__init__.py` was not going to work. SQLAlchemy's `db.create_all()` creates *brand new* tables like `friendships` and `friday_prizes`, but it completely ignores missing columns on tables that already exist — so the first query against `User` would crash with `OperationalError: no such column: users.is_public`.

The obvious fix was writing a small startup migration helper `ensure_schema_updates()` that reads `PRAGMA table_info(...)` on SQLite and runs `ALTER TABLE ... ADD COLUMN` for anything missing. That immediately ran into a classic SQLite limitation on the `username` column:

```sql
-- BEFORE — SQLite refuses this outright
ALTER TABLE users ADD COLUMN username VARCHAR(40) UNIQUE;
-- OperationalError: Cannot add a UNIQUE column
```

SQLite does not let you declare `UNIQUE` inline during `ALTER TABLE ... ADD COLUMN`. The fix was to add the column without the inline constraint and create a unique index right after it:

```python
# AFTER — works cleanly on both fresh and pre-existing sonora.db files
if 'username' not in user_cols:
    conn.execute(text("ALTER TABLE users ADD COLUMN username VARCHAR(40)"))
...
conn.execute(
    text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users (username)")
)
```

I tested this against both a synthetic pre-friends database in `tests/test_profiles_and_friends.py` and a live copy of the real `instance/sonora.db`. Both existing users and all 58 inventory rows stayed intact, defaulted cleanly (`is_public=True`, `is_permanent_legendary=False`), and the new tables came up straight away.

---

## 3.5.2 Editable profiles and privacy controls

Next I built `app/routes/profile.py` along with `profile.html` and `profile_edit.html`.

I deliberately kept the profile fields simple — Spotify display name and avatar come straight from Spotify (just like the rest of the app), and on top of that the user can edit:
- **Sonora username (`@handle`)** — optional, 3–30 characters (`letters, numbers, _, ., -`)
- **Short bio** — up to 200 characters
- **Favourite artist** — up to 100 characters
- **Profile privacy** — `PUBLIC` (appears in friends search, viewable by anyone) or `PRIVATE` (hidden from search, viewable only by accepted friends and the owner)

On the profile page itself I also added a compact stats strip (Songs Collected, Legendary count, Day Streak, Friends count) and a **Friday Always-Legendary Prizes** showcase section so winning on Fridays gives you something permanent to show off on your profile.

### Validation & privacy catches

A couple of things needed careful handling while building this:

1. **Username normalisation & case-insensitive duplicates**: If one user saves `nathan_d` and another types `@NATHAN_D`, stripping any leading `@` and lowercasing before checking `func.lower(User.username) == username` stops near-duplicate handles slipping through. Validation failures return HTTP `400` and re-render `profile_edit.html` with the user's typed values preserved so they do not lose what they wrote.
2. **Hiding from search is not real privacy on its own**: My first thought was just filtering `User.is_public == True` in the search query. The problem is that anyone who knew or guessed another user's Spotify ID could still type `/profile/<user_id>` directly into the URL bar — or submit a `POST /friends/request/<user_id>` directly — and bypass the privacy setting completely.

To close both gaps properly I added a shared `can_view_profile(viewer_id, target_user)` check in `app/social.py`:

```python
def can_view_profile(viewer_id, target_user):
    """A profile is visible to its owner, accepted friends, or anyone if public."""
    if not target_user:
        return False
    if viewer_id == target_user.id:
        return True
    if target_user.is_public:
        return True
    return are_friends(viewer_id, target_user.id)
```

If a non-friend opens a private user's `/profile/<id>`, the route renders a locked `PRIVATE PROFILE` panel with none of their bio, favourite artist, stats, or prizes passed to the template. And `send_friend_request()` also rejects requests aimed at private profiles. On the flip side, if two people are *already* accepted friends and one of them later flips their profile to Private, they do not lose each other — existing friends can still view each other's profiles and keep competing on the leaderboard.

---

## 3.5.3 Friends search and the friend request workflow

Next came `app/routes/friends.py` and `friends.html`.

The search bar runs `GET /friends/?q=...` and calls `search_public_users(query, exclude_user_id=current_user.id)`. It strips any leading `@` and matches case-insensitively across `User.username`, `User.display_name` (Spotify username), and `User.id` — **strictly** filtered by `User.is_public.is_(True)` and `User.id != current_user.id`.

### Edge cases caught while building friends search & requests

1. **SQL `LIKE` wildcard quirk**: If a user searches for `%` or `_` inside an unescaped `ilike(f'%{query}%')`, SQL treats `%` as "match everything" and dumps every public user in the database. Adding `_escape_like()` and `escape='\\'` fixed that immediately so `%` searches for a literal percent sign instead.
2. **Self-adds & duplicate requests**: `send_friend_request()` blocks `target_id == current_user.id` and always checks `get_friendship_between(current_user.id, target_id)` in *both* directions before inserting.
3. **Reverse-direction race / double request**: What if User A sends a request to User B, and before noticing it, User B searches for User A and clicks `+ ADD FRIEND`? Because `UniqueConstraint('requester_id', 'addressee_id')` only checks one direction, inserting `(B, A)` while `(A, B)` is already pending would have created two conflicting friendship rows. Instead, `send_friend_request()` detects that the target already sent a pending request to the current user and automatically promotes that existing row to `status = 'accepted'` — clean, zero duplicates, and exactly what both users wanted.
4. **Authorisation on accept / decline / cancel**: Every action verifies the logged-in user's role on the row (`addressee_id == current_user.id` for accept/decline; `requester_id == current_user.id` for cancel; either party for remove) so a third user cannot tamper with someone else's pending request ID.

---

## 3.5.4 Weekly Friends Leaderboards

With friendships working, I replaced the blank placeholder in `app/routes/leaderboard.py` and `leaderboard.html` with the real friends leaderboard.

### Making daily reveals add up towards Friday

The core rule is that songs collected per day add up across the week, building up to the Friday prize. Since each day's pool is stored in `DailyPool` with a `pool_date` and `revealed` boolean, counting `DailyPool` rows where `revealed == True` and `pool_date` falls within the active week gives the exact cumulative total without needing a separate counter table that could drift out of sync.

The trickiest small piece of maths here was defining the week window so that **Friday is always the final day (Day 7)** of the competition week, rather than resetting mid-week on Monday:

- Saturday = Day 1 (new week starts)
- Sunday → Thursday = Days 2–6 (daily reveals keep stacking up)
- Friday = Day 7 (Prize Day!)

In Python, `date.weekday()` maps Monday=`0` through Friday=`4`, Saturday=`5`, Sunday=`6`. Getting the most recent Saturday cleanly for every single day of the week is just:

```python
def get_leaderboard_week_bounds(today=None):
    today = today or date.today()
    days_since_saturday = (today.weekday() - 5) % 7
    week_start = today - timedelta(days=days_since_saturday)
    week_end = week_start + timedelta(days=6)  # Always Friday
    return week_start, week_end
```

I wrote a parametrised test across all 7 days of a week (Sat 28 Nov through Fri 4 Dec) to make sure there were no off-by-one bugs at the Saturday or Friday boundaries, and also verified that reveals from the *previous* Friday (`27 Nov`) are completely excluded from the current week.

### Ranking, tiebreaking, and stakeholder usability

For every participant (`current_user` + all accepted friends), `build_friends_leaderboard()` runs three grouped aggregate queries (`songs_today`, `songs_week`, and `total_vault`) instead of looping per user, then sorts by `(-songs_week, -songs_today, display_name.lower(), user_id)`.

To satisfy the tiebreaking requirement from section 2.8/2.9 (e.g. scores `40, 40, 35, 20, 10` → ranks `1, 1, 3, 4, 5`), I used standard competition ranking:

```python
prev_score = None
current_rank = 0
for idx, row in enumerate(rows, start=1):
    if row['songs_week'] != prev_score:
        current_rank = idx
        prev_score = row['songs_week']
    row['rank'] = current_rank
```

Any rank shared by more than one user gets a `TIE` pill next to their `#rank`. Each row displays:
- Rank (`#1`, `#2`, etc.) with `LEAD` or `TIE` indicator
- Spotify profile picture (with the same initials-box fallback from section 3.2/3.3 if `profile_image_url` is `None`)
- Spotify username (`display_name`) and custom `@username` if set
- Today's reveals, total vault count, and the big cumulative **This Week** score
- Full row highlight in gold (`bg-tertiary-fixed` + hard brutalist shadow + `YOU` badge) for the logged-in user regardless of whether they are `#1` or `#5` — directly delivering on Nathan's feedback from section 2.10!

It also updates the existing `LeaderboardEntry` rows in the database (`songs_revealed_today`, `current_rank`, `last_updated`) so that table is now actively maintained rather than sitting empty.

And while I was here, I also finally added `@login_required` to `/leaderboard/` and `/trade/` (as well as `/friends/` and `/profile/`), closing the security gap I flagged back in section 3.3 where logged-out users could still open those pages.

---

## 3.5.5 The Friday Always-Legendary Prize (and the biggest logic trap of the phase)

Every Friday (`today.weekday() == 4`), whoever is ranked `#1` on their friends leaderboard (with at least 1 friend and at least 1 song revealed that week) gets a golden **CLAIM FRIDAY LEGENDARY** button at the top of `/leaderboard/`.

When they click it (`POST /leaderboard/claim-friday-prize`), `claim_friday_prize()` in `app/social.py`:
1. Verifies it is actually Friday and that the user has not already claimed a `FridayPrize` for today's date.
2. Verifies the user has at least 1 friend, has revealed at least 1 song this week, is ranked `#1` (if two friends tie for `#1`, both are rank `#1` and both can claim), and has a `DailyPool` generated for today.
3. Picks a song from today's `DailyPool` (preferring an unrevealed track they don't already own as a permanent Legendary, falling back gracefully if all tracks in today's pool are already revealed).
4. Marks that `DailyPool` entry as `revealed = True`, creates (or upgrades) the `UserInventory` row with `rarity_tier = 'Legendary'` and **`is_permanent_legendary = True`**, and inserts a `FridayPrize` record — all committed together in one transaction.

### The big bug I caught before it ruined the whole feature

Back in section 3.4, I built `sync_song_rarity()` and `sync_inventory_rarities()` in `app/routes/pool.py` to recalculate every single `UserInventory` row's rarity tier from how many users own that song whenever `/home/` loads:

```python
# BEFORE — would silently wipe out a Friday prize's Legendary status!
def sync_song_rarity(song_id):
    owner_count = UserInventory.query.filter_by(spotify_song_id=song_id).count()
    tier = assign_rarity(owner_count)
    UserInventory.query.filter_by(spotify_song_id=song_id).update({'rarity_tier': tier})
    return tier
```

If 20 people on Sonora owned "Planet Caravan" and the Friday winner unlocked it as their Friday prize, the very next time *anyone* revealed that song or the winner loaded `/home/`, `sync_inventory_rarities()` would see 21 owners (`> 15`) and immediately overwrite the winner's Friday prize back down to `'Common'`! That completely broke the rule that a Friday prize song **ALWAYS WILL BE LEGENDARY** no matter how many people own it.

To fix this cleanly across the entire app:

1. In `app/rarity.py`, `assign_rarity(owner_count, permanent_legendary=False)` checks `if permanent_legendary: return 'Legendary'` before any owner-count threshold.
2. In `app/routes/pool.py`, `sync_song_rarity()` now only updates rows where `is_permanent_legendary.is_(False)`, and explicitly keeps `is_permanent_legendary.is_(True)` rows at `'Legendary'`:

```python
# AFTER — normal copies scale with owner count, Friday prizes stay Legendary forever
def sync_song_rarity(song_id):
    owner_count = UserInventory.query.filter_by(spotify_song_id=song_id).count()
    tier = assign_rarity(owner_count)
    UserInventory.query.filter(
        UserInventory.spotify_song_id == song_id,
        UserInventory.is_permanent_legendary.is_(False),
    ).update({'rarity_tier': tier})
    UserInventory.query.filter(
        UserInventory.spotify_song_id == song_id,
        UserInventory.is_permanent_legendary.is_(True),
    ).update({'rarity_tier': 'Legendary'})
    return tier
```

3. `sync_inventory_rarities()` passes `permanent_legendary=bool(is_perm)` into `assign_rarity()`, so even if 25 or 1,000 other users collect the exact same song, everyone else's normal copy drops to `Common` while the Friday winner's copy stays locked as `Legendary` forever — and shows up with a gold **`★ ALWAYS LEGENDARY`** badge in both the Vault and Home recently-found list.

---

## 3.5.6 Navigation & UI cleanups discovered along the way

While wiring up the new pages I also ran into two small UI glitches and sorted them out immediately:

1. **Bottom nav hardcoded to 4 tabs**: `.mobile-navigation-item` in `main.css` had `width: 25%`, which broke when I added the fifth tab (`FRIENDS`) alongside `POOL`, `VAULT`, `TRADE`, and `RANK`. Switching it to `flex: 1` made all 5 tabs sit evenly at every viewport width. I also wired the top-right profile avatar on `home.html`, `vault.html`, `friends.html`, `leaderboard.html`, and `profile.html` to open `/profile/` directly.
2. **Flash messages hidden under the fixed top header**: In `base.html`, `get_flashed_messages()` rendered right at the very top of `<body>`, which sat *underneath* the `position: fixed; top: 0` top navigation bar so success/error flashes (like "Profile updated" or "FRIDAY PRIZE UNLOCKED!") were barely visible. Moving them into a fixed `.flash-stack` at `top: 72px` with brutalist black borders, hard shadows, and click-to-dismiss fixed feedback across every page in the app.

---

## 3.5.7 Testing (Friends, Profiles, Privacy, Leaderboards & Friday Prize)

All 42 automated tests in `pytest` (`test_rarity.py`, `test_pool.py`, `test_profiles_and_friends.py`, and `test_leaderboard_and_friday_prize.py`) pass with zero regressions.

| Test no | Test | Test type | Pre-condition | Expected outcome | Actual result | Criteria met |
|---|---|---|---|---|---|---|
| 1 | Logged-out access to `/profile/`, `/profile/edit`, `/friends/`, `/leaderboard/`, `/trade/` | Security | No active session | Redirected (302) to login page | All 5 routes returned 302 redirect to login | YES |
| 2 | View own profile | Functional | Logged in as `u1` | Displays Spotify display name, `PUBLIC PROFILE` badge, stats | Rendered `NOEL`, `PUBLIC PROFILE`, and stats cards cleanly | YES |
| 3 | Edit profile (username, bio, favourite artist, privacy) | Functional | Logged in, POST `/profile/edit` with `@Vinyl_Noel`, bio, artist, `private` | Stripped `@`, lowercased to `vinyl_noel`, saved all fields, switched to `PRIVATE PROFILE` | Persisted in DB and rendered updated profile immediately | YES |
| 4 | Edit profile with duplicate username (different case) | Validation | `u2` owns `nathan_d`; `u1` submits `NATHAN_D` | HTTP 400 with "already taken" error, DB unchanged | Returned 400, flashed error, `u1.username` stayed `None` | YES |
| 5 | Edit profile with invalid characters / >200 char bio | Boundary / Invalid | `u1` submits `bad name!!` or 201-char bio | Rejected with HTTP 400 | Both rejected cleanly with HTTP 400 | YES |
| 6 | Friends search matches public users (case-insensitive & `@` prefix) | Functional | `u2` public (`nathan_d`), `u3` private (`nathan_ghost`) | Searching `NATHAN` or `@nathan_d` returns `u2` only; excludes `u3` and self | `u2` shown, private `u3` hidden, self excluded | YES |
| 7 | Friends search with SQL wildcard `%` | Security / Edge | Public users exist in DB | Does not dump all public users | Returned no false matches (`_escape_like` worked) | YES |
| 8 | Direct URL `/profile/<private_id>` as non-friend | Security / Privacy | `u2` is Private, not friends with `u1` | Locked `PRIVATE PROFILE` view, zero bio/artist/stats leaked | Locked panel rendered; bio and favourite artist absent from HTML | YES |
| 9 | Send friend request to Private user via direct POST | Security / Privacy | `u2` is Private | Request blocked, 0 rows added to `friendships` | Flashed privacy error, `Friendship.query.count() == 0` | YES |
| 10 | Existing friend switches profile to Private | Boundary | `u1` and `u2` already accepted friends; `u2` sets Private | `u1` can still view `u2`'s profile and see them on leaderboard | Profile details visible to accepted friend `u1` | YES |
| 11 | Full friend request lifecycle (send, accept, list, remove, cancel, decline) | Functional | `u1`, `u2`, `u3` public | Each state transitions cleanly; unauthorized `u3` cannot accept `u1→u2` | All transitions verified; `u3` blocked from accepting `u1→u2` | YES |
| 12 | Self-add, duplicate request, and reverse-direction request | Boundary / Edge | `u1` requests `u1`; `u1` requests `u2` twice; `u3` requests `u1` while `u1→u3` pending | Self blocked; duplicate ignored; reverse request auto-accepts without duplicates | Zero duplicate rows; reverse request cleanly promoted to `accepted` | YES |
| 13 | Legacy SQLite DB migration (`ensure_schema_updates`) | Regression | Pre-friends SQLite DB (missing new columns) with existing user + inventory | Adds missing columns + unique index without losing rows (and without SQLite `ADD COLUMN UNIQUE` crash) | Upgraded cleanly; existing `Legacy Noel` and inventory preserved (also verified on copy of real `instance/sonora.db`) | YES |
| 14 | Saturday–Friday week bounds across all 7 weekdays | Boundary | Each date from Sat 28 Nov to Fri 4 Dec 2026 | Every day maps to `(2026-11-28, 2026-12-04)` | All 7 parametrised cases passed | YES |
| 15 | Daily reveals add up across the week; previous week & non-friends excluded | Functional | Reveals on prev Fri, Sat, Thu, Fri + high-scoring stranger | Only Sat–Fri reveals for user + friends counted; `LeaderboardEntry` synced | `u1` got `9` (3+4+2), `today=2`, stranger excluded, `LeaderboardEntry` updated | YES |
| 16 | Leaderboard tiebreaking & current user highlight | Functional | 5 friends with scores `40, 40, 35, 20, 10`; logged in as `#4` | Ranks `1, 1, 3, 4, 5`; `TIE` badge on tied `#1`; `YOU` highlighted on `#4`; Spotify names + avatars rendered | Exact ranks `1, 1, 3, 4, 5`, `TIE` and `YOU` and profile images all rendered | YES |
| 17 | Friday Prize claim on Friday as `#1` | Functional | Friday (`2026-12-04`), `u1` is `#1` with friend & unrevealed Friday pool song | Song marked revealed, saved as `Legendary` + `is_permanent_legendary=True`, `FridayPrize` logged, shown on leaderboard & vault | Unlocked "Planet Caravan" as `★ ALWAYS LEGENDARY` in DB, leaderboard, and vault | YES |
| 18 | Friday Prize stays ALWAYS LEGENDARY with 26 total owners | Regression / Critical | `u1` owns Friday prize copy; 25 other users also own the same song; `sync_song_rarity` + `sync_inventory_rarities` run | All 25 other copies drop to `Common`; `u1`'s copy stays `Legendary` | `crowd_0` became `Common`, `u1` remained `Legendary` (`is_permanent_legendary=True`) | YES |
| 19 | Friday Prize upgrades already-owned `Common` song & locks it | Boundary | `u1` already owns pool song as `Common` alongside 20 other users | Upgraded to `Legendary` + `is_permanent_legendary=True`, survives re-sync | Upgraded and stayed `Legendary` after `sync_inventory_rarities()` | YES |
| 20 | Friday Prize double-claim & eligibility guards | Invalid / Boundary | Claim twice on Friday; claim on Thursday; 0 friends; 0 songs; rank `#2`; no daily pool today | Every ineligible case rejected cleanly with helpful message and no extra `FridayPrize` row | All 6 guard checks rejected cleanly | YES |

---

## 3.5.8 Where the app is now and what is left next

Users can now customise their Sonora profile (username, bio, favourite artist, and Public/Private privacy), search public profiles by username, manage friend requests and friends lists, compete on a weekly friends leaderboard where every day's daily pool reveals add up (displaying Spotify usernames, profile pictures, ranks, ties, and their own highlighted row), and every Friday the `#1` leader can unlock a permanent **ALWAYS LEGENDARY** song from their Friday daily pool that keeps its Legendary tier forever regardless of how many users collect it.

Still left to build in the upcoming phases:
1. **Trading system (`/trade/`)** — initiating, accepting, declining, and locking songs with `in_pending_trade` inside an atomic database transaction.
2. **Group pools & Group leaderboards** — shared 300-song group pools using the `Group` and `GroupMembership` models.
3. **Album completion badges & notifications** — persisting `AlbumCompletion` records and triggering badge popups when an album hits 100%.
4. **Smaller cleanups** — extracting the shared header/bottom nav into Jinja partials/blocks in `base.html`, wiring up dark mode persistence (`User.dark_mode`), and replacing the hardcoded `login.html` daily drop box and decorative `SPIN NOW` button.
