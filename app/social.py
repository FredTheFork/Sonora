import random
from datetime import date, datetime, timedelta
from sqlalchemy import func, or_, and_
from app.extensions import db
from app.models import (
    User,
    Song,
    DailyPool,
    UserInventory,
    Friendship,
    FridayPrize,
    LeaderboardEntry,
)


def _escape_like(value):
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def get_friendship_between(user_a_id, user_b_id):
    """Return the Friendship row between two users regardless of direction, or None."""
    if not user_a_id or not user_b_id or user_a_id == user_b_id:
        return None
    return Friendship.query.filter(
        or_(
            and_(Friendship.requester_id == user_a_id, Friendship.addressee_id == user_b_id),
            and_(Friendship.requester_id == user_b_id, Friendship.addressee_id == user_a_id),
        )
    ).first()


def get_accepted_friend_ids(user_id):
    """Return a list of user IDs who are accepted friends with user_id."""
    rows = Friendship.query.filter(
        Friendship.status == 'accepted',
        or_(Friendship.requester_id == user_id, Friendship.addressee_id == user_id),
    ).all()
    friend_ids = []
    for row in rows:
        friend_ids.append(row.addressee_id if row.requester_id == user_id else row.requester_id)
    return friend_ids


def are_friends(user_a_id, user_b_id):
    friendship = get_friendship_between(user_a_id, user_b_id)
    return bool(friendship and friendship.status == 'accepted')


def can_view_profile(viewer_id, target_user):
    """A profile is visible to its owner, accepted friends, or anyone if public."""
    if not target_user:
        return False
    if viewer_id == target_user.id:
        return True
    if target_user.is_public:
        return True
    return are_friends(viewer_id, target_user.id)


def get_pending_incoming_count(user_id):
    return Friendship.query.filter_by(addressee_id=user_id, status='pending').count()


def search_public_users(query_text, exclude_user_id, limit=25):
    """Search public user profiles by username, Spotify display name, or Spotify ID."""
    cleaned = (query_text or '').strip()
    if cleaned.startswith('@'):
        cleaned = cleaned[1:].strip()
    if not cleaned:
        return []

    pattern = f'%{_escape_like(cleaned)}%'
    return (
        User.query.filter(
            User.is_public.is_(True),
            User.id != exclude_user_id,
            or_(
                User.username.ilike(pattern, escape='\\'),
                User.display_name.ilike(pattern, escape='\\'),
                User.id.ilike(pattern, escape='\\'),
            ),
        )
        .order_by(func.lower(func.coalesce(User.display_name, User.id)).asc())
        .limit(limit)
        .all()
    )


def get_leaderboard_week_bounds(today=None):
    """Return (week_start, week_end) for the Saturday-to-Friday leaderboard week.

    Every day's revealed songs add up across the week, concluding on Friday
    when the Friday Legendary Prize unlocks.
    """
    today = today or date.today()
    days_since_saturday = (today.weekday() - 5) % 7
    week_start = today - timedelta(days=days_since_saturday)
    week_end = week_start + timedelta(days=6)  # Always Friday
    return week_start, week_end


def build_friends_leaderboard(current_user_id, today=None, sync_entries=True):
    """Calculate the current user's friends leaderboard for the active week."""
    today = today or date.today()
    week_start, week_end = get_leaderboard_week_bounds(today)

    friend_ids = get_accepted_friend_ids(current_user_id)
    participant_ids = [current_user_id] + [fid for fid in friend_ids if fid != current_user_id]

    users = User.query.filter(User.id.in_(participant_ids)).all()

    today_counts = dict(
        db.session.query(DailyPool.user_id, func.count(DailyPool.id))
        .filter(
            DailyPool.user_id.in_(participant_ids),
            DailyPool.pool_date == today,
            DailyPool.revealed.is_(True),
        )
        .group_by(DailyPool.user_id)
        .all()
    )

    week_counts = dict(
        db.session.query(DailyPool.user_id, func.count(DailyPool.id))
        .filter(
            DailyPool.user_id.in_(participant_ids),
            DailyPool.pool_date >= week_start,
            DailyPool.pool_date <= week_end,
            DailyPool.revealed.is_(True),
        )
        .group_by(DailyPool.user_id)
        .all()
    )

    vault_counts = dict(
        db.session.query(UserInventory.user_id, func.count(UserInventory.id))
        .filter(UserInventory.user_id.in_(participant_ids))
        .group_by(UserInventory.user_id)
        .all()
    )

    rows = []
    for u in users:
        rows.append({
            'user_id': u.id,
            'display_name': u.display_name or 'Spotify User',
            'username': u.username,
            'profile_image_url': u.profile_image_url,
            'songs_today': int(today_counts.get(u.id, 0)),
            'songs_week': int(week_counts.get(u.id, 0)),
            'total_vault': int(vault_counts.get(u.id, 0)),
            'is_current_user': u.id == current_user_id,
        })

    rows.sort(
        key=lambda r: (
            -r['songs_week'],
            -r['songs_today'],
            (r['display_name'] or '').lower(),
            r['user_id'],
        )
    )

    # Standard competition ranking (1, 1, 3, 4...) so tied scores share rank
    prev_score = None
    current_rank = 0
    for idx, row in enumerate(rows, start=1):
        if row['songs_week'] != prev_score:
            current_rank = idx
            prev_score = row['songs_week']
        row['rank'] = current_rank

    rank_counts = {}
    for row in rows:
        rank_counts[row['rank']] = rank_counts.get(row['rank'], 0) + 1
    for row in rows:
        row['is_tied'] = rank_counts[row['rank']] > 1

    if sync_entries and rows:
        now = datetime.utcnow()
        existing_entries = {
            e.user_id: e
            for e in LeaderboardEntry.query.filter(
                LeaderboardEntry.group_id.is_(None),
                LeaderboardEntry.user_id.in_(participant_ids),
            ).all()
        }
        for row in rows:
            entry = existing_entries.get(row['user_id'])
            if entry:
                entry.songs_revealed_today = row['songs_today']
                entry.current_rank = row['rank']
                entry.last_updated = now
            else:
                db.session.add(
                    LeaderboardEntry(
                        user_id=row['user_id'],
                        group_id=None,
                        songs_revealed_today=row['songs_today'],
                        current_rank=row['rank'],
                        last_updated=now,
                    )
                )
        db.session.commit()

    current_user_row = next((r for r in rows if r['is_current_user']), None)
    leader_score = rows[0]['songs_week'] if rows else 0
    is_friday = today.weekday() == 4
    days_until_friday = (4 - today.weekday()) % 7

    return {
        'rows': rows,
        'week_start': week_start,
        'week_end': week_end,
        'today': today,
        'is_friday': is_friday,
        'days_until_friday': days_until_friday,
        'friend_count': len(friend_ids),
        'current_user_row': current_user_row,
        'leader_score': leader_score,
    }


def get_friday_prize_status(user_id, leaderboard_data=None, today=None):
    """Inspect whether the user can claim (or has already claimed) today's Friday prize."""
    today = today or date.today()
    if leaderboard_data is None:
        leaderboard_data = build_friends_leaderboard(user_id, today=today, sync_entries=False)

    is_friday = today.weekday() == 4
    existing_prize = FridayPrize.query.filter_by(user_id=user_id, prize_date=today).first()
    claimed_song = None
    if existing_prize:
        claimed_song = db.session.get(Song, existing_prize.spotify_song_id)

    has_pool_today = (
        DailyPool.query.filter_by(user_id=user_id, pool_date=today).first() is not None
    )

    current_row = leaderboard_data.get('current_user_row')
    friend_count = leaderboard_data.get('friend_count', 0)

    eligible = False
    reason = None

    if existing_prize:
        reason = 'claimed'
    elif not is_friday:
        reason = 'not_friday'
    elif friend_count < 1:
        reason = 'no_friends'
    elif not current_row or current_row['songs_week'] <= 0:
        reason = 'no_songs_this_week'
    elif current_row['rank'] != 1:
        reason = 'not_first'
    elif not has_pool_today:
        reason = 'no_pool_today'
    else:
        eligible = True
        reason = 'eligible'

    return {
        'is_friday': is_friday,
        'claimed': existing_prize is not None,
        'prize': existing_prize,
        'claimed_song': claimed_song,
        'eligible': eligible,
        'has_pool_today': has_pool_today,
        'reason': reason,
    }


def claim_friday_prize(user_id, today=None):
    """Unlock an ALWAYS LEGENDARY song from the user's Friday daily pool.

    The unlocked song is flagged is_permanent_legendary=True on UserInventory
    so it stays Legendary forever regardless of how many users own it.
    """
    today = today or date.today()

    if today.weekday() != 4:
        return False, None, 'The Friday Legendary Prize can only be claimed on Fridays.'

    existing_prize = FridayPrize.query.filter_by(user_id=user_id, prize_date=today).first()
    if existing_prize:
        return False, None, 'You have already claimed your Friday Legendary Prize for today.'

    lb = build_friends_leaderboard(user_id, today=today, sync_entries=False)
    if lb['friend_count'] < 1:
        return False, None, 'Add at least one friend to compete for the Friday Legendary Prize.'

    current_row = lb['current_user_row']
    if not current_row or current_row['songs_week'] <= 0:
        return False, None, 'Reveal at least one song this week to qualify for the Friday Legendary Prize.'

    if current_row['rank'] != 1:
        return False, None, 'Only the #1 ranked leader on your friends leaderboard can claim the Friday prize.'

    todays_pool = DailyPool.query.filter_by(user_id=user_id, pool_date=today).all()
    if not todays_pool:
        return False, None, 'Open your Daily Pool first so today\'s songs are generated before claiming your prize.'

    already_permanent = {
        row.spotify_song_id
        for row in UserInventory.query.filter_by(
            user_id=user_id, is_permanent_legendary=True
        ).all()
    }

    # Prefer an unrevealed song from today's pool that isn't already a permanent legendary
    unrevealed_fresh = [
        e for e in todays_pool if not e.revealed and e.spotify_song_id not in already_permanent
    ]
    unrevealed_any = [e for e in todays_pool if not e.revealed]
    pool_fresh = [e for e in todays_pool if e.spotify_song_id not in already_permanent]

    candidates = unrevealed_fresh or unrevealed_any or pool_fresh or todays_pool
    chosen_entry = random.choice(candidates)

    now = datetime.utcnow()
    if not chosen_entry.revealed:
        chosen_entry.revealed = True
        chosen_entry.revealed_at = now

    inv_item = UserInventory.query.filter_by(
        user_id=user_id, spotify_song_id=chosen_entry.spotify_song_id
    ).first()
    if inv_item:
        inv_item.rarity_tier = 'Legendary'
        inv_item.is_permanent_legendary = True
    else:
        inv_item = UserInventory(
            user_id=user_id,
            spotify_song_id=chosen_entry.spotify_song_id,
            rarity_tier='Legendary',
            is_permanent_legendary=True,
            collected_at=now,
        )
        db.session.add(inv_item)

    prize = FridayPrize(
        user_id=user_id,
        spotify_song_id=chosen_entry.spotify_song_id,
        prize_date=today,
        claimed_at=now,
    )
    db.session.add(prize)
    db.session.commit()

    song = db.session.get(Song, chosen_entry.spotify_song_id)
    return True, {'song': song, 'prize': prize, 'inventory_item': inv_item}, None
