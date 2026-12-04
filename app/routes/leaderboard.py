from datetime import date
from flask import Blueprint, render_template, redirect, url_for, flash
from flask_login import login_required, current_user
from app.social import (
    build_friends_leaderboard,
    get_friday_prize_status,
    claim_friday_prize,
    get_pending_incoming_count,
)

leaderboard_bp = Blueprint('leaderboard', __name__, url_prefix='/leaderboard')


def _today():
    return date.today()


@leaderboard_bp.route('/')
@login_required
def leaderboard():
    today = _today()
    lb = build_friends_leaderboard(current_user.id, today=today, sync_entries=True)
    prize_status = get_friday_prize_status(current_user.id, leaderboard_data=lb, today=today)
    pending_requests_count = get_pending_incoming_count(current_user.id)

    return render_template(
        'leaderboard.html',
        user=current_user,
        leaderboard=lb,
        prize_status=prize_status,
        pending_requests_count=pending_requests_count,
    )


@leaderboard_bp.route('/claim-friday-prize', methods=['POST'])
@login_required
def claim_prize():
    today = _today()
    ok, result, error = claim_friday_prize(current_user.id, today=today)
    if not ok:
        flash(error, 'error')
    else:
        song = result.get('song')
        song_title = song.song_name if song else 'a song from your daily pool'
        flash(
            f'FRIDAY PRIZE UNLOCKED! "{song_title}" is now ALWAYS LEGENDARY in your Vault!',
            'success',
        )
    return redirect(url_for('leaderboard.leaderboard'))
