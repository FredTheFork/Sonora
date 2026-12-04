from flask import Blueprint, render_template
from flask_login import login_required

trade_bp = Blueprint('trade', __name__, url_prefix='/trade')


@trade_bp.route('/')
@login_required
def trade():
    return render_template("trade.html")
