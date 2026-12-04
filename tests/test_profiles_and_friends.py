import sqlite3
from datetime import datetime, timedelta

import pytest

from config import Config
from app.extensions import db
from app.models import User, Song, UserInventory, Friendship


def make_user(
    user_id,
    display_name=None,
    username=None,
    bio='',
    favorite_artist='',
    is_public=True,
    profile_image_url=None,
):
    u = User(
        id=user_id,
        display_name=display_name or user_id,
        username=username,
        bio=bio,
        favorite_artist=favorite_artist,
        is_public=is_public,
        profile_image_url=profile_image_url,
        spotify_access_token='tok',
        spotify_refresh_token='ref',
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.session.add(u)
    db.session.commit()
    return u


def login_client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = user_id
        sess['_fresh'] = True
    return client


def test_social_routes_require_login(app):
    client = app.test_client()
    for path in ['/profile/', '/profile/edit', '/friends/', '/leaderboard/', '/trade/']:
        resp = client.get(path)
        assert resp.status_code == 302, f'{path} should redirect when logged out'


def test_view_and_edit_own_profile(app):
    with app.app_context():
        make_user('u1', display_name='Noel', profile_image_url='http://img/noel.jpg')

    client = login_client(app, 'u1')
    resp = client.get('/profile/')
    assert resp.status_code == 200
    assert 'NOEL' in resp.get_data(as_text=True).upper()
    assert 'PUBLIC PROFILE' in resp.get_data(as_text=True)

    resp = client.post(
        '/profile/edit',
        data={
            'username': '@Vinyl_Noel',
            'bio': 'Collecting rare Sabbath pressings',
            'favorite_artist': 'Black Sabbath',
            'visibility': 'private',
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '@vinyl_noel' in html
    assert 'Collecting rare Sabbath pressings' in html
    assert 'Black Sabbath' in html
    assert 'PRIVATE PROFILE' in html

    with app.app_context():
        u = db.session.get(User, 'u1')
        assert u.username == 'vinyl_noel'
        assert u.bio == 'Collecting rare Sabbath pressings'
        assert u.favorite_artist == 'Black Sabbath'
        assert u.is_public is False


def test_edit_profile_rejects_duplicate_and_invalid_username(app):
    with app.app_context():
        make_user('u1', display_name='Noel')
        make_user('u2', display_name='Nathan', username='nathan_d')

    client = login_client(app, 'u1')

    # Case-insensitive collision with u2
    resp = client.post(
        '/profile/edit',
        data={'username': 'NATHAN_D', 'bio': '', 'favorite_artist': '', 'visibility': 'public'},
    )
    assert resp.status_code == 400
    assert 'already taken' in resp.get_data(as_text=True).lower()

    # Invalid characters
    resp = client.post(
        '/profile/edit',
        data={'username': 'bad name!!', 'bio': '', 'favorite_artist': '', 'visibility': 'public'},
    )
    assert resp.status_code == 400

    # Bio over 200 chars
    resp = client.post(
        '/profile/edit',
        data={'username': 'valid_user', 'bio': 'x' * 201, 'favorite_artist': '', 'visibility': 'public'},
    )
    assert resp.status_code == 400

    with app.app_context():
        assert db.session.get(User, 'u1').username is None


def test_friends_search_finds_public_users_and_hides_private_users(app):
    with app.app_context():
        make_user('u1', display_name='Noel', username='noel_main', is_public=True)
        make_user('u2', display_name='Nathan Dell', username='nathan_d', is_public=True)
        make_user('u3', display_name='Gavin Secret', username='nathan_ghost', is_public=False)

    client = login_client(app, 'u1')

    # Search by username / display name finds public u2, excludes private u3
    resp = client.get('/friends/?q=NATHAN')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Nathan Dell' in html
    assert '@nathan_d' in html
    assert 'Gavin Secret' not in html
    assert 'nathan_ghost' not in html

    # Leading @ works too
    resp = client.get('/friends/?q=@nathan_d')
    assert 'Nathan Dell' in resp.get_data(as_text=True)

    # Current user never shows up in their own search
    resp = client.get('/friends/?q=noel')
    assert 'NO PUBLIC PROFILES MATCHED' in resp.get_data(as_text=True)

    # SQL LIKE wildcard % does not dump all users
    resp = client.get('/friends/?q=%')
    assert 'Nathan Dell' not in resp.get_data(as_text=True)


def test_private_profile_blocks_non_friends_but_allows_friends(app):
    with app.app_context():
        make_user('u1', display_name='Noel', is_public=True)
        make_user(
            'u2',
            display_name='Secret Gavin',
            bio='Top secret bio text',
            favorite_artist='Secret Band',
            is_public=False,
        )

    client = login_client(app, 'u1')

    # Direct URL visit as stranger -> locked, nothing leaked
    resp = client.get('/profile/u2')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'PRIVATE PROFILE' in html
    assert 'Top secret bio text' not in html
    assert 'Secret Band' not in html

    # Cannot send a friend request to a private profile either
    resp = client.post('/friends/request/u2', follow_redirects=True)
    assert 'private profile' in resp.get_data(as_text=True).lower()
    with app.app_context():
        assert Friendship.query.count() == 0

    # Once they are already accepted friends (e.g. made private later), friend CAN view profile
    with app.app_context():
        db.session.add(Friendship(requester_id='u1', addressee_id='u2', status='accepted'))
        db.session.commit()

    resp = client.get('/profile/u2')
    html = resp.get_data(as_text=True)
    assert 'Top secret bio text' in html
    assert 'Secret Band' in html


def test_friend_request_accept_decline_cancel_and_remove_flow(app):
    with app.app_context():
        make_user('u1', display_name='Noel', is_public=True)
        make_user('u2', display_name='Nathan', is_public=True)
        make_user('u3', display_name='Gavin', is_public=True)

    c1 = login_client(app, 'u1')
    c2 = login_client(app, 'u2')
    c3 = login_client(app, 'u3')

    # Self-add blocked
    c1.post('/friends/request/u1')
    with app.app_context():
        assert Friendship.query.count() == 0

    # u1 sends request to u2
    c1.post('/friends/request/u2')
    with app.app_context():
        req = Friendship.query.filter_by(requester_id='u1', addressee_id='u2').first()
        assert req is not None and req.status == 'pending'
        req_id = req.id

    # Duplicate request does not create another row
    c1.post('/friends/request/u2')
    with app.app_context():
        assert Friendship.query.count() == 1

    # Unauthorized user u3 cannot accept u1->u2 request
    c3.post(f'/friends/accept/{req_id}')
    with app.app_context():
        assert db.session.get(Friendship, req_id).status == 'pending'

    # u2 accepts
    c2.post(f'/friends/accept/{req_id}')
    with app.app_context():
        assert db.session.get(Friendship, req_id).status == 'accepted'

    # Both see each other in /friends/
    assert 'Nathan' in c1.get('/friends/').get_data(as_text=True)
    assert 'Noel' in c2.get('/friends/').get_data(as_text=True)

    # Remove friend
    c1.post('/friends/remove/u2')
    with app.app_context():
        assert Friendship.query.count() == 0

    # Reverse-direction request auto-accepts cleanly
    c1.post('/friends/request/u3')
    c3.post('/friends/request/u1')
    with app.app_context():
        assert Friendship.query.count() == 1
        assert Friendship.query.first().status == 'accepted'

    # Cancel outgoing request
    c1.post('/friends/request/u2')
    with app.app_context():
        out_id = Friendship.query.filter_by(requester_id='u1', addressee_id='u2').first().id
    c1.post(f'/friends/cancel/{out_id}')
    with app.app_context():
        assert db.session.get(Friendship, out_id) is None

    # Decline incoming request
    c2.post('/friends/request/u1')
    with app.app_context():
        in_id = Friendship.query.filter_by(requester_id='u2', addressee_id='u1').first().id
    c1.post(f'/friends/decline/{in_id}')
    with app.app_context():
        assert db.session.get(Friendship, in_id) is None


def test_legacy_sqlite_database_upgrades_without_data_loss(tmp_path):
    """Simulate an existing pre-friends instance/sonora.db and verify migration."""
    db_file = tmp_path / 'legacy.db'
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE users (
            id VARCHAR NOT NULL PRIMARY KEY,
            display_name VARCHAR(100),
            profile_image_url VARCHAR(300),
            spotify_access_token VARCHAR(500),
            spotify_refresh_token VARCHAR(500),
            token_expires_at DATETIME,
            dark_mode BOOLEAN,
            created_at DATETIME
        );
        CREATE TABLE songs (
            spotify_song_id VARCHAR NOT NULL PRIMARY KEY,
            song_name VARCHAR(200),
            artist_name VARCHAR(200),
            artist_monthly_listeners INTEGER,
            spotify_album_id VARCHAR,
            album_name VARCHAR(200),
            album_total_tracks INTEGER,
            album_artwork_url VARCHAR(300)
        );
        CREATE TABLE user_inventory (
            id INTEGER NOT NULL PRIMARY KEY,
            user_id VARCHAR NOT NULL,
            spotify_song_id VARCHAR,
            rarity_tier VARCHAR(20),
            collected_at DATETIME,
            in_pending_trade BOOLEAN
        );
        INSERT INTO users (id, display_name) VALUES ('old_u1', 'Legacy Noel');
        INSERT INTO songs (spotify_song_id, song_name) VALUES ('s1', 'Old Track');
        INSERT INTO user_inventory (user_id, spotify_song_id, rarity_tier) VALUES ('old_u1', 's1', 'Common');
        """
    )
    conn.commit()
    conn.close()

    Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + str(db_file)
    from app import create_app

    app = create_app()
    with app.app_context():
        u = db.session.get(User, 'old_u1')
        assert u is not None
        assert u.display_name == 'Legacy Noel'
        assert u.is_public is True
        assert u.bio == ''

        inv = UserInventory.query.filter_by(user_id='old_u1', spotify_song_id='s1').first()
        assert inv is not None
        assert inv.is_permanent_legendary is False
