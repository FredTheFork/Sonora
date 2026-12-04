from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from app.extensions import db
from app.models import User, Friendship
from app.social import (
    get_accepted_friend_ids,
    get_friendship_between,
    search_public_users,
)

friends_bp = Blueprint('friends', __name__, url_prefix='/friends')


def _safe_redirect_target(fallback_endpoint='friends.friends_home'):
    next_url = (request.form.get('next') or '').strip()
    if next_url.startswith('/') and not next_url.startswith('//'):
        return next_url
    return url_for(fallback_endpoint)


@friends_bp.route('/')
@login_required
def friends_home():
    query = (request.args.get('q') or '').strip()
    search_results = []
    if query:
        matched_users = search_public_users(query, exclude_user_id=current_user.id)
        for u in matched_users:
            rel = get_friendship_between(current_user.id, u.id)
            if not rel:
                rel_status = 'none'
            elif rel.status == 'accepted':
                rel_status = 'friends'
            elif rel.requester_id == current_user.id:
                rel_status = 'outgoing_pending'
            else:
                rel_status = 'incoming_pending'
            search_results.append({
                'user': u,
                'status': rel_status,
                'friendship_id': rel.id if rel else None,
            })

    incoming_rows = (
        db.session.query(Friendship, User)
        .join(User, Friendship.requester_id == User.id)
        .filter(
            Friendship.addressee_id == current_user.id,
            Friendship.status == 'pending',
        )
        .order_by(Friendship.created_at.desc())
        .all()
    )

    outgoing_rows = (
        db.session.query(Friendship, User)
        .join(User, Friendship.addressee_id == User.id)
        .filter(
            Friendship.requester_id == current_user.id,
            Friendship.status == 'pending',
        )
        .order_by(Friendship.created_at.desc())
        .all()
    )

    friend_ids = get_accepted_friend_ids(current_user.id)
    friends = (
        User.query.filter(User.id.in_(friend_ids))
        .order_by(User.display_name.asc())
        .all()
        if friend_ids
        else []
    )

    return render_template(
        'friends.html',
        user=current_user,
        query=query,
        search_results=search_results,
        incoming_requests=incoming_rows,
        outgoing_requests=outgoing_rows,
        friends=friends,
        pending_requests_count=len(incoming_rows),
    )


@friends_bp.route('/request/<target_id>', methods=['POST'])
@login_required
def send_friend_request(target_id):
    if target_id == current_user.id:
        flash('You cannot add yourself as a friend.', 'error')
        return redirect(_safe_redirect_target())

    target = db.session.get(User, target_id)
    if not target:
        flash('User not found.', 'error')
        return redirect(_safe_redirect_target())

    existing = get_friendship_between(current_user.id, target_id)
    if existing:
        if existing.status == 'accepted':
            flash(f'You are already friends with {target.display_name or target.id}.', 'info')
        elif existing.requester_id == current_user.id:
            flash('Friend request already sent.', 'info')
        else:
            # Target already sent us a request — accept it cleanly instead of duplicating
            existing.status = 'accepted'
            existing.accepted_at = datetime.utcnow()
            db.session.commit()
            flash(f'You are now friends with {target.display_name or target.id}!', 'success')
        return redirect(_safe_redirect_target())

    if not target.is_public:
        flash('This user has a private profile and cannot be added from search.', 'error')
        return redirect(_safe_redirect_target())

    friendship = Friendship(
        requester_id=current_user.id,
        addressee_id=target_id,
        status='pending',
    )
    db.session.add(friendship)
    db.session.commit()
    flash(f'Friend request sent to {target.display_name or target.id}.', 'success')
    return redirect(_safe_redirect_target())


@friends_bp.route('/accept/<int:friendship_id>', methods=['POST'])
@login_required
def accept_friend_request(friendship_id):
    friendship = db.session.get(Friendship, friendship_id)
    if (
        not friendship
        or friendship.addressee_id != current_user.id
        or friendship.status != 'pending'
    ):
        flash('Friend request not found.', 'error')
        return redirect(_safe_redirect_target())

    friendship.status = 'accepted'
    friendship.accepted_at = datetime.utcnow()
    db.session.commit()

    requester = db.session.get(User, friendship.requester_id)
    name = requester.display_name if requester else friendship.requester_id
    flash(f'Accepted friend request from {name}.', 'success')
    return redirect(_safe_redirect_target())


@friends_bp.route('/decline/<int:friendship_id>', methods=['POST'])
@login_required
def decline_friend_request(friendship_id):
    friendship = db.session.get(Friendship, friendship_id)
    if (
        not friendship
        or friendship.addressee_id != current_user.id
        or friendship.status != 'pending'
    ):
        flash('Friend request not found.', 'error')
        return redirect(_safe_redirect_target())

    db.session.delete(friendship)
    db.session.commit()
    flash('Friend request declined.', 'info')
    return redirect(_safe_redirect_target())


@friends_bp.route('/cancel/<int:friendship_id>', methods=['POST'])
@login_required
def cancel_friend_request(friendship_id):
    friendship = db.session.get(Friendship, friendship_id)
    if (
        not friendship
        or friendship.requester_id != current_user.id
        or friendship.status != 'pending'
    ):
        flash('Pending request not found.', 'error')
        return redirect(_safe_redirect_target())

    db.session.delete(friendship)
    db.session.commit()
    flash('Friend request cancelled.', 'info')
    return redirect(_safe_redirect_target())


@friends_bp.route('/remove/<target_id>', methods=['POST'])
@login_required
def remove_friend(target_id):
    friendship = get_friendship_between(current_user.id, target_id)
    if not friendship or friendship.status != 'accepted':
        flash('Friendship not found.', 'error')
        return redirect(_safe_redirect_target())

    db.session.delete(friendship)
    db.session.commit()
    flash('Friend removed.', 'info')
    return redirect(_safe_redirect_target())
