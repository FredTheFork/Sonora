import re
from datetime import date, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from sqlalchemy import func, or_
from app.extensions import db
from app.models import User, Song, UserInventory, FridayPrize
from app.social import (
    can_view_profile,
    get_accepted_friend_ids,
    get_friendship_between,
    get_pending_incoming_count,
)

profile_bp = Blueprint('profile', __name__, url_prefix='/profile')

USERNAME_PATTERN = re.compile(r'^[a-zA-Z0-9_.-]{3,30}$')


def _calculate_streak(user_id):
    days = (
        db.session.query(UserInventory.collected_at)
        .filter(UserInventory.user_id == user_id)
        .order_by(UserInventory.collected_at.desc())
        .all()
    )
    if not days:
        return 0
    seen = {d[0].date() for d in days if d[0]}
    today = date.today()
    cursor = today if today in seen else today - timedelta(days=1)
    streak = 0
    while cursor in seen:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _render_profile(target_user):
    is_own = target_user.id == current_user.id
    visible = can_view_profile(current_user.id, target_user)
    friendship = None if is_own else get_friendship_between(current_user.id, target_user.id)
    pending_requests_count = get_pending_incoming_count(current_user.id)

    if not visible:
        return render_template(
            'profile.html',
            user=current_user,
            profile_user=target_user,
            is_own=False,
            is_private_locked=True,
            friendship=friendship,
            pending_requests_count=pending_requests_count,
        )

    total_songs = UserInventory.query.filter_by(user_id=target_user.id).count()
    legendary_count = UserInventory.query.filter(
        UserInventory.user_id == target_user.id,
        or_(
            func.lower(UserInventory.rarity_tier) == 'legendary',
            UserInventory.is_permanent_legendary.is_(True),
        ),
    ).count()
    friends_count = len(get_accepted_friend_ids(target_user.id))
    streak = _calculate_streak(target_user.id)

    prize_rows = (
        db.session.query(FridayPrize, Song)
        .join(Song, FridayPrize.spotify_song_id == Song.spotify_song_id)
        .filter(FridayPrize.user_id == target_user.id)
        .order_by(FridayPrize.prize_date.desc())
        .all()
    )
    friday_prizes = [
        {
            'prize_date': prize.prize_date,
            'song_name': song.song_name or 'UNKNOWN',
            'artist_name': song.artist_name or 'UNKNOWN',
            'image': song.album_artwork_url,
        }
        for prize, song in prize_rows
    ]

    return render_template(
        'profile.html',
        user=current_user,
        profile_user=target_user,
        is_own=is_own,
        is_private_locked=False,
        friendship=friendship,
        total_songs=total_songs,
        legendary_count=legendary_count,
        friends_count=friends_count,
        streak=streak,
        friday_prizes=friday_prizes,
        pending_requests_count=pending_requests_count,
    )


@profile_bp.route('/')
@login_required
def my_profile():
    return _render_profile(current_user)


@profile_bp.route('/edit', methods=['GET', 'POST'])
@login_required
def edit_profile():
    pending_requests_count = get_pending_incoming_count(current_user.id)

    if request.method == 'POST':
        raw_username = (request.form.get('username') or '').strip()
        if raw_username.startswith('@'):
            raw_username = raw_username[1:].strip()
        username = raw_username.lower() if raw_username else None

        bio = (request.form.get('bio') or '').strip()
        favorite_artist = (request.form.get('favorite_artist') or '').strip()
        visibility = (request.form.get('visibility') or 'public').strip().lower()
        is_public = visibility == 'public'

        errors = []
        if username:
            if not USERNAME_PATTERN.match(username):
                errors.append(
                    'Username must be 3–30 characters using letters, numbers, underscores, dots, or hyphens.'
                )
            else:
                taken = User.query.filter(
                    func.lower(User.username) == username,
                    User.id != current_user.id,
                ).first()
                if taken:
                    errors.append('That username is already taken. Try another one.')

        if len(bio) > 200:
            errors.append('Bio must be 200 characters or fewer.')

        if len(favorite_artist) > 100:
            errors.append('Favourite artist must be 100 characters or fewer.')

        if errors:
            for err in errors:
                flash(err, 'error')
            return render_template(
                'profile_edit.html',
                user=current_user,
                form_data={
                    'username': raw_username,
                    'bio': bio,
                    'favorite_artist': favorite_artist,
                    'is_public': is_public,
                },
                pending_requests_count=pending_requests_count,
            ), 400

        current_user.username = username
        current_user.bio = bio
        current_user.favorite_artist = favorite_artist
        current_user.is_public = is_public
        db.session.commit()

        flash('Profile updated.', 'success')
        return redirect(url_for('profile.my_profile'))

    return render_template(
        'profile_edit.html',
        user=current_user,
        form_data={
            'username': current_user.username or '',
            'bio': current_user.bio or '',
            'favorite_artist': current_user.favorite_artist or '',
            'is_public': bool(current_user.is_public),
        },
        pending_requests_count=pending_requests_count,
    )


@profile_bp.route('/<user_id>')
@login_required
def view_profile(user_id):
    target_user = db.session.get(User, user_id)
    if not target_user:
        abort(404)
    return _render_profile(target_user)
