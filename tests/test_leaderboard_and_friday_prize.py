from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest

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
from app.rarity import assign_rarity
from app.routes.pool import sync_song_rarity, sync_inventory_rarities
from app.social import (
    get_leaderboard_week_bounds,
    build_friends_leaderboard,
    claim_friday_prize,
)


FRIDAY = date(2026, 12, 4)    # Friday
THURSDAY = date(2026, 12, 3)  # Thursday (same week: Sat Nov 28 - Fri Dec 4)
SATURDAY_START = date(2026, 11, 28)
PREV_FRIDAY = date(2026, 11, 27)  # Previous week — must NOT count in this week


def add_user(user_id, display_name=None, username=None, profile_image_url=None):
    u = User(
        id=user_id,
        display_name=display_name or user_id,
        username=username,
        profile_image_url=profile_image_url,
        is_public=True,
        spotify_access_token='tok',
        spotify_refresh_token='ref',
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.session.add(u)
    db.session.commit()
    return u


def add_song(song_id, name=None, artist='Test Artist'):
    s = db.session.get(Song, song_id)
    if not s:
        s = Song(
            spotify_song_id=song_id,
            song_name=name or f'Song {song_id}',
            artist_name=artist,
            spotify_album_id=f'alb_{song_id}',
            album_name=f'Album {song_id}',
            album_total_tracks=10,
            album_artwork_url=f'http://img/{song_id}.jpg',
        )
        db.session.add(s)
        db.session.commit()
    return s


def make_friends(u1_id, u2_id):
    db.session.add(
        Friendship(
            requester_id=u1_id,
            addressee_id=u2_id,
            status='accepted',
            accepted_at=datetime.utcnow(),
        )
    )
    db.session.commit()


def add_pool_reveals(user_id, pool_date, count, revealed=True, prefix='s'):
    for i in range(count):
        sid = f'{prefix}_{pool_date.isoformat()}_{i}'
        add_song(sid, name=f'Track {sid}')
        db.session.add(
            DailyPool(
                user_id=user_id,
                spotify_song_id=sid,
                pool_date=pool_date,
                revealed=revealed,
                revealed_at=datetime.utcnow() if revealed else None,
            )
        )
    db.session.commit()


def login_client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = user_id
        sess['_fresh'] = True
    return client


@pytest.mark.parametrize(
    'day',
    [
        date(2026, 11, 28),  # Sat
        date(2026, 11, 29),  # Sun
        date(2026, 11, 30),  # Mon
        date(2026, 12, 1),   # Tue
        date(2026, 12, 2),   # Wed
        date(2026, 12, 3),   # Thu
        date(2026, 12, 4),   # Fri
    ],
)
def test_week_bounds_cover_saturday_through_friday(day):
    start, end = get_leaderboard_week_bounds(day)
    assert start == date(2026, 11, 28)
    assert end == date(2026, 12, 4)
    assert start.weekday() == 5  # Saturday
    assert end.weekday() == 4    # Friday


def test_daily_reveals_add_up_across_the_week_and_ignore_previous_week(app):
    with app.app_context():
        add_user('u1', display_name='Noel', profile_image_url='http://img/noel.jpg')
        add_user('u2', display_name='Nathan', profile_image_url='http://img/nathan.jpg')
        add_user('stranger', display_name='Stranger')
        make_friends('u1', 'u2')

        # Previous week reveals — must NOT be included
        add_pool_reveals('u1', PREV_FRIDAY, 10, revealed=True, prefix='old')

        # This week reveals across multiple days
        add_pool_reveals('u1', SATURDAY_START, 3, revealed=True, prefix='u1sat')
        add_pool_reveals('u1', THURSDAY, 4, revealed=True, prefix='u1thu')
        add_pool_reveals('u1', FRIDAY, 2, revealed=True, prefix='u1fri')
        add_pool_reveals('u1', FRIDAY, 5, revealed=False, prefix='u1unrev')  # unrevealed

        add_pool_reveals('u2', THURSDAY, 5, revealed=True, prefix='u2thu')
        add_pool_reveals('u2', FRIDAY, 1, revealed=True, prefix='u2fri')

        # Non-friend with huge score — must NOT appear on u1's friends leaderboard
        add_pool_reveals('stranger', FRIDAY, 50, revealed=True, prefix='str')

        lb = build_friends_leaderboard('u1', today=FRIDAY, sync_entries=True)
        assert len(lb['rows']) == 2
        assert lb['rows'][0]['user_id'] == 'u1'
        assert lb['rows'][0]['songs_week'] == 9   # 3 + 4 + 2
        assert lb['rows'][0]['songs_today'] == 2
        assert lb['rows'][0]['rank'] == 1

        assert lb['rows'][1]['user_id'] == 'u2'
        assert lb['rows'][1]['songs_week'] == 6   # 5 + 1
        assert lb['rows'][1]['songs_today'] == 1
        assert lb['rows'][1]['rank'] == 2

        # LeaderboardEntry table was synced
        entry_u1 = LeaderboardEntry.query.filter_by(user_id='u1', group_id=None).first()
        assert entry_u1 is not None
        assert entry_u1.songs_revealed_today == 2
        assert entry_u1.current_rank == 1


def test_leaderboard_tiebreaking_and_display(app):
    """Mirrors design section 2.9: 5 users with 40, 40, 35, 20, 10 -> ranks 1, 1, 3, 4, 5."""
    with app.app_context():
        scores = [
            ('u1', 'AlphaUser', 'http://img/a.jpg', 20),
            ('u2', 'BravoUser', 'http://img/b.jpg', 40),
            ('u3', 'CharlieUser', None, 40),
            ('u4', 'DeltaUser', 'http://img/d.jpg', 35),
            ('u5', 'EchoUser', 'http://img/e.jpg', 10),
        ]
        for uid, name, img, count in scores:
            add_user(uid, display_name=name, profile_image_url=img)
            add_pool_reveals(uid, FRIDAY, count, revealed=True, prefix=uid)

        for uid in ['u2', 'u3', 'u4', 'u5']:
            make_friends('u1', uid)

        lb = build_friends_leaderboard('u1', today=FRIDAY)
        ranks_by_user = {r['user_id']: (r['rank'], r['is_tied']) for r in lb['rows']}
        assert ranks_by_user['u2'] == (1, True)
        assert ranks_by_user['u3'] == (1, True)
        assert ranks_by_user['u4'] == (3, False)
        assert ranks_by_user['u1'] == (4, False)
        assert ranks_by_user['u5'] == (5, False)

    client = login_client(app, 'u1')
    with patch('app.routes.leaderboard._today', return_value=FRIDAY):
        resp = client.get('/leaderboard/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # Spotify usernames, profile pictures, tied ranks, and current user highlight
    assert 'AlphaUser' in html
    assert 'BravoUser' in html
    assert 'CharlieUser' in html
    assert 'http://img/b.jpg' in html
    assert 'TIE' in html
    assert 'YOU' in html
    assert '#4' in html


def test_friday_prize_unlocks_always_legendary_that_survives_mass_ownership(app):
    """The Friday prize song MUST stay Legendary even when 25+ users own it."""
    with app.app_context():
        add_user('u1', display_name='Winner Noel')
        add_user('u2', display_name='Friend Nathan')
        make_friends('u1', 'u2')

        # u1 leads the week (5 reveals Thu) vs u2 (2 reveals Thu)
        add_pool_reveals('u1', THURSDAY, 5, revealed=True, prefix='w1')
        add_pool_reveals('u2', THURSDAY, 2, revealed=True, prefix='w2')

        # u1's Friday daily pool has one unrevealed song 'prize_track'
        add_song('prize_track', name='Planet Caravan', artist='Black Sabbath')
        db.session.add(
            DailyPool(
                user_id='u1',
                spotify_song_id='prize_track',
                pool_date=FRIDAY,
                revealed=False,
            )
        )
        db.session.commit()

    client = login_client(app, 'u1')
    with patch('app.routes.leaderboard._today', return_value=FRIDAY):
        resp = client.post('/leaderboard/claim-friday-prize', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Planet Caravan' in html
    assert 'ALWAYS LEGENDARY' in html

    # Verify DB state immediately after claim
    with app.app_context():
        pool_row = DailyPool.query.filter_by(user_id='u1', spotify_song_id='prize_track', pool_date=FRIDAY).first()
        assert pool_row.revealed is True

        inv_u1 = UserInventory.query.filter_by(user_id='u1', spotify_song_id='prize_track').first()
        assert inv_u1 is not None
        assert inv_u1.rarity_tier == 'Legendary'
        assert inv_u1.is_permanent_legendary is True

        prize = FridayPrize.query.filter_by(user_id='u1', prize_date=FRIDAY).first()
        assert prize is not None
        assert prize.spotify_song_id == 'prize_track'

        # Now 25 OTHER users also own 'prize_track' (26 total owners -> normally Common!)
        for i in range(25):
            uid = f'crowd_{i}'
            add_user(uid)
            db.session.add(
                UserInventory(user_id=uid, spotify_song_id='prize_track', rarity_tier='Legendary')
            )
        db.session.commit()

        # Run BOTH rarity sync functions!
        sync_song_rarity('prize_track')
        db.session.commit()
        sync_inventory_rarities()

        # Every normal owner was downgraded to Common...
        crowd_copy = UserInventory.query.filter_by(user_id='crowd_0', spotify_song_id='prize_track').first()
        assert crowd_copy.rarity_tier == 'Common'

        # ...while u1's Friday prize copy is STILL Legendary!
        inv_u1 = UserInventory.query.filter_by(user_id='u1', spotify_song_id='prize_track').first()
        assert inv_u1.rarity_tier == 'Legendary'
        assert inv_u1.is_permanent_legendary is True

    # Vault also displays the permanent Legendary badge
    vault_html = client.get('/vault/').get_data(as_text=True)
    assert 'ALWAYS LEGENDARY' in vault_html

    # Cannot claim a second time on the same Friday
    with patch('app.routes.leaderboard._today', return_value=FRIDAY):
        resp2 = client.post('/leaderboard/claim-friday-prize', follow_redirects=True)
    assert 'already claimed' in resp2.get_data(as_text=True).lower()
    with app.app_context():
        assert FridayPrize.query.filter_by(user_id='u1', prize_date=FRIDAY).count() == 1


def test_friday_prize_upgrades_existing_common_copy_and_locks_it(app):
    with app.app_context():
        add_user('u1', display_name='Noel')
        add_user('u2', display_name='Nathan')
        make_friends('u1', 'u2')
        add_pool_reveals('u1', THURSDAY, 4, revealed=True, prefix='w1')
        add_pool_reveals('u2', THURSDAY, 1, revealed=True, prefix='w2')

        # u1 already owns 'pop_hit' as Common, along with 20 other users
        add_song('pop_hit', name='Massive Hit')
        db.session.add(
            UserInventory(user_id='u1', spotify_song_id='pop_hit', rarity_tier='Common')
        )
        for i in range(20):
            add_user(f'fan_{i}')
            db.session.add(
                UserInventory(user_id=f'fan_{i}', spotify_song_id='pop_hit', rarity_tier='Common')
            )
        db.session.add(
            DailyPool(user_id='u1', spotify_song_id='pop_hit', pool_date=FRIDAY, revealed=True)
        )
        db.session.commit()

        ok, result, err = claim_friday_prize('u1', today=FRIDAY)
        assert ok is True
        assert err is None

        sync_inventory_rarities()
        inv = UserInventory.query.filter_by(user_id='u1', spotify_song_id='pop_hit').first()
        assert inv.rarity_tier == 'Legendary'
        assert inv.is_permanent_legendary is True


def test_friday_prize_eligibility_guards(app):
    with app.app_context():
        add_user('u1', display_name='Noel')
        add_user('u2', display_name='Nathan')

        # 1. Not Friday -> rejected
        ok, _, err = claim_friday_prize('u1', today=THURSDAY)
        assert ok is False and 'fridays' in err.lower()

        # 2. Friday, but 0 friends -> rejected
        ok, _, err = claim_friday_prize('u1', today=FRIDAY)
        assert ok is False and 'friend' in err.lower()

        # 3. Friday with friend, but 0 songs revealed this week -> rejected
        make_friends('u1', 'u2')
        ok, _, err = claim_friday_prize('u1', today=FRIDAY)
        assert ok is False and 'reveal at least one song' in err.lower()

        # 4. Friday, u2 is ahead so u1 is #2 -> rejected
        add_pool_reveals('u1', THURSDAY, 2, revealed=True, prefix='u1')
        add_pool_reveals('u2', THURSDAY, 5, revealed=True, prefix='u2')
        ok, _, err = claim_friday_prize('u1', today=FRIDAY)
        assert ok is False and '#1' in err

        # 5. u2 is #1, but has no Friday daily pool generated yet -> rejected
        ok, _, err = claim_friday_prize('u2', today=FRIDAY)
        assert ok is False and 'daily pool' in err.lower()


def test_assign_rarity_permanent_legendary_override():
    assert assign_rarity(1000, permanent_legendary=True) == 'Legendary'
    assert assign_rarity(None, permanent_legendary=True) == 'Legendary'
    assert assign_rarity(1000, permanent_legendary=False) == 'Common'
