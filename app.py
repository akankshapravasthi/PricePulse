from flask import Flask, render_template, request, session, redirect, url_for, flash, jsonify
import requests as http_requests
from bs4 import BeautifulSoup
import random
import sqlite3
import os
import json
from urllib.parse import quote_plus
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from concurrent.futures import ThreadPoolExecutor, as_completed
from scrapers import scrape_amazon, scrape_flipkart, scrape_myntra

app = Flask(__name__)
app.secret_key = os.urandom(24)

# -------------------- DATABASE --------------------
DB_PATH = os.path.join(os.path.dirname(__file__), 'pricepulse.db')


def get_db():
    """Get a database connection."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Initialize the database with required tables."""
    conn = get_db()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS price_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            product_name TEXT NOT NULL,
            product_image TEXT DEFAULT '',
            source TEXT DEFAULT '',
            current_price REAL NOT NULL,
            target_price REAL NOT NULL,
            original_price REAL DEFAULT 0,
            discount TEXT DEFAULT '',
            rating TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            is_reached INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_id INTEGER NOT NULL,
            price REAL NOT NULL,
            checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (alert_id) REFERENCES price_alerts(id) ON DELETE CASCADE
        )
    ''')
    conn.commit()

    # Seed history with the alert's original price if it has no history yet
    # (covers alerts created before this table existed, and brand-new alerts)
    existing_alerts = conn.execute('SELECT id, current_price FROM price_alerts').fetchall()
    for a in existing_alerts:
        has_history = conn.execute(
            'SELECT 1 FROM price_history WHERE alert_id = ? LIMIT 1', (a['id'],)
        ).fetchone()
        if not has_history:
            conn.execute(
                'INSERT INTO price_history (alert_id, price) VALUES (?, ?)',
                (a['id'], a['current_price'])
            )
    conn.commit()
    conn.close()


# Initialize DB on startup
init_db()


# -------------------- AUTH HELPERS --------------------
def get_current_user():
    """Get the current logged-in user from session."""
    if 'user_id' in session:
        conn = get_db()
        user = conn.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()
        conn.close()
        return user
    return None


def login_required(f):
    """Decorator to require login."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


# -------------------- HEADERS --------------------
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

# Store brands for source labeling
STORE_SOURCES = {
    "apple": "Apple Store",
    "samsung": "Samsung",
    "nike": "Nike",
    "hp": "HP",
    "dell": "Dell",
    "lenovo": "Lenovo",
}



# -------------------- API: DUMMYJSON --------------------
def search_products_api(query):
    """Search products using DummyJSON API (reliable, free, no auth)."""
    try:
        url = f"https://dummyjson.com/products/search?q={query}&limit=12"
        response = http_requests.get(url, timeout=10)

        if response.status_code != 200:
            return []

        data = response.json()
        products = []

        for p in data.get("products", []):
            brand = (p.get("brand") or "").lower()
            source = STORE_SOURCES.get(brand, p.get("brand") or p.get("category", "Store").replace("-", " ").title())

            original_price = p["price"]
            discount_pct = p.get("discountPercentage", 0)
            discounted_price = round(original_price * (1 - discount_pct / 100), 2)

            inr_price = round(discounted_price * 83)
            inr_original = round(original_price * 83)

            products.append({
                "name": p["title"],
                "price": f"₹{inr_price:,}",
                "original_price": f"₹{inr_original:,}" if discount_pct > 0 else "",
                "image": p.get("thumbnail", ""),
                "link": f"https://www.amazon.in/s?k={quote_plus(p['title'])}",
                "source": source,
                "rating": f"{p.get('rating', 0):.1f}",
                "discount": f"{discount_pct:.0f}% off" if discount_pct > 0 else "",
                "description": p.get("description", ""),
            })

        return products
    except Exception:
        return []


# -------------------- COMBINED SEARCH --------------------
def parse_price(price_str):
    """Extract numeric value from price string like ₹1,234."""
    try:
        cleaned = price_str.replace('₹', '').replace('Rs.', '').replace('Rs', '').replace(',', '').strip()
        return float(cleaned)
    except (ValueError, AttributeError):
        return 0


def search_all(query):
    """Search Amazon, Flipkart, Myntra + DummyJSON API.
    Each scraper runs with its own error handling so one failure
    doesn't break the whole search.
    """
    combined = []

    # Always get API results first (fast, always works)
    try:
        api_results = search_products_api(query)
        if api_results:
            combined.extend(api_results)
            print(f"  [API] returned {len(api_results)} results")
    except Exception as e:
        print(f"  [API] error: {e}")

    # Try each Selenium scraper individually
    for scraper, name in [
        (scrape_amazon, 'Amazon'),
        (scrape_flipkart, 'Flipkart'),
        (scrape_myntra, 'Myntra'),
    ]:
        try:
            results = scraper(query, 5)
            if results:
                combined.extend(results)
                print(f"  [{name}] returned {len(results)} results")
            else:
                print(f"  [{name}] returned 0 results")
        except Exception as e:
            print(f"  [{name}] error: {e}")

    if not combined:
        return combined

    # Parse prices for comparison
    for item in combined:
        item['_raw_price'] = parse_price(item.get('price', '0'))

    prices = [item['_raw_price'] for item in combined if item['_raw_price'] > 0]

    if prices:
        min_price = min(prices)
        max_price = max(prices)
        avg_price = sum(prices) / len(prices)

        for item in combined:
            p = item['_raw_price']
            if p <= 0:
                item['price_tag'] = ''
                item['price_tag_color'] = ''
            elif p == min_price and len(prices) > 1:
                item['price_tag'] = 'Lowest Price'
                item['price_tag_color'] = 'green'
            elif p == max_price and len(prices) > 1:
                item['price_tag'] = 'Highest Price'
                item['price_tag_color'] = 'red'
            elif p < avg_price:
                item['price_tag'] = 'Below Avg'
                item['price_tag_color'] = 'green'
            else:
                item['price_tag'] = 'Above Avg'
                item['price_tag_color'] = 'orange'

    # Sort by price (lowest first)
    combined.sort(key=lambda x: x.get('_raw_price', 0))

    return combined


# -------------------- PRICE HISTORY / RE-CHECKING --------------------
def find_current_price_for(product_name):
    """Re-search for a product by name and return the best-matching current price.
    Uses the fast API search (scrapers are too slow/unreliable to run on a schedule
    for every alert, but you can swap search_all(product_name) in here if you want
    live-site rechecking instead).
    """
    try:
        results = search_products_api(product_name)
        if not results:
            return None
        # Best-effort match: just take the top result for that query
        top = results[0]
        return parse_price(top.get('price', '0'))
    except Exception:
        return None


def check_single_alert(alert_id):
    """Re-check price for one alert, log history, update status. Returns the new price or None."""
    conn = get_db()
    alert = conn.execute('SELECT * FROM price_alerts WHERE id = ?', (alert_id,)).fetchone()
    if not alert or not alert['is_active']:
        conn.close()
        return None

    new_price = find_current_price_for(alert['product_name'])
    if new_price is None or new_price <= 0:
        conn.close()
        return None

    is_reached = 1 if new_price <= alert['target_price'] else 0

    conn.execute(
        'UPDATE price_alerts SET current_price = ?, is_reached = ? WHERE id = ?',
        (new_price, is_reached, alert_id)
    )
    conn.execute(
        'INSERT INTO price_history (alert_id, price) VALUES (?, ?)',
        (alert_id, new_price)
    )
    conn.commit()
    conn.close()
    return new_price


def check_all_active_alerts():
    """Scheduled job: re-check every active alert and log a new history point."""
    conn = get_db()
    alerts = conn.execute('SELECT id FROM price_alerts WHERE is_active = 1').fetchall()
    conn.close()

    print(f"[scheduler] checking {len(alerts)} active alert(s)...")
    for a in alerts:
        try:
            check_single_alert(a['id'])
        except Exception as e:
            print(f"[scheduler] error checking alert {a['id']}: {e}")


def start_scheduler():
    """Start the background job that periodically re-checks prices."""
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        print("APScheduler not installed - background price checks disabled. "
              "Run: pip install APScheduler")
        return None

    scheduler = BackgroundScheduler(daemon=True)
    # Every 6 hours by default - adjust as you like (e.g. hours=1 for a live demo)
    scheduler.add_job(check_all_active_alerts, 'interval', hours=6, id='price_check_job')
    scheduler.start()
    print("[scheduler] started - checking active alerts every 6 hours")
    return scheduler


# -------------------- DEALS DATA --------------------
def get_trending_deals():
    """Fetch trending deals from the API."""
    try:
        url = "https://dummyjson.com/products?limit=30&select=title,price,discountPercentage,thumbnail,brand,category,rating"
        response = http_requests.get(url, timeout=10)

        if response.status_code != 200:
            return []

        data = response.json()
        products = data.get("products", [])
        products.sort(key=lambda x: x.get("discountPercentage", 0), reverse=True)

        deals = []
        for p in products[:8]:
            original_price = p["price"]
            discount_pct = p.get("discountPercentage", 0)
            discounted_price = round(original_price * (1 - discount_pct / 100), 2)

            inr_price = round(discounted_price * 83)
            inr_original = round(original_price * 83)

            brand = (p.get("brand") or "").lower()
            source = STORE_SOURCES.get(brand, p.get("brand") or p.get("category", "Store").replace("-", " ").title())

            deals.append({
                "name": p["title"],
                "price": f"₹{inr_price:,}",
                "original_price": f"₹{inr_original:,}",
                "image": p.get("thumbnail", ""),
                "link": f"https://www.amazon.in/s?k={quote_plus(p['title'])}",
                "discount": f"{discount_pct:.0f}% off",
                "source": source,
                "rating": f"{p.get('rating', 0):.1f}",
                "tag": random.choice(["Lowest Ever", "Below Avg Price", "Hot Deal", "Best Seller"]),
            })

        return deals
    except Exception:
        return []


# -------------------- CONTEXT PROCESSOR --------------------
@app.context_processor
def inject_user():
    """Make current_user available in all templates."""
    return dict(current_user=get_current_user())


# -------------------- AUTH ROUTES --------------------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('home'))

    error = None
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not email or not password:
            error = "Please fill in all fields."
        else:
            conn = get_db()
            user = conn.execute('SELECT * FROM users WHERE email = ?', (email,)).fetchone()
            conn.close()

            if user and check_password_hash(user['password_hash'], password):
                session['user_id'] = user['id']
                session['user_name'] = user['name']
                return redirect(url_for('home'))
            else:
                error = "Invalid email or password."

    return render_template('login.html', active='profile', error=error)


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if 'user_id' in session:
        return redirect(url_for('home'))

    error = None
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        confirm = request.form.get('confirm', '')

        if not name or not email or not password:
            error = "Please fill in all fields."
        elif password != confirm:
            error = "Passwords do not match."
        elif len(password) < 6:
            error = "Password must be at least 6 characters."
        else:
            conn = get_db()
            existing = conn.execute('SELECT id FROM users WHERE email = ?', (email,)).fetchone()

            if existing:
                conn.close()
                error = "An account with this email already exists."
            else:
                conn.execute(
                    'INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)',
                    (name, email, generate_password_hash(password))
                )
                conn.commit()
                conn.close()
                return redirect(url_for('login'))

    return render_template('signup.html', active='profile', error=error)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('home'))


# -------------------- PAGE ROUTES --------------------
@app.route('/')
def home():
    return render_template('index.html', active='home')


@app.route('/deals', methods=['GET', 'POST'])
def deals():
    query = None
    search_results = []

    if request.method == 'POST':
        query = request.form.get('query', '').strip()
        if query:
            try:
                search_results = search_products_api(query)
            except Exception:
                search_results = []

    deals_data = get_trending_deals()
    return render_template(
        'deals.html',
        active='deals',
        deals=deals_data,
        search_results=search_results,
        query=query,
    )


@app.route('/search', methods=['GET', 'POST'])
def search():
    query = None
    results = []
    error = None

    if request.method == 'POST':
        query = request.form.get('query', '').strip()

        if query:
            try:
                results = search_all(query)
                if not results:
                    error = None
            except Exception as e:
                error = f"Search failed: {str(e)}. Please try again."

    return render_template(
        'search.html',
        active='search',
        results=results,
        query=query,
        error=error
    )


@app.route('/alerts')
def alerts():
    user_alerts = []
    if 'user_id' in session:
        conn = get_db()
        rows = conn.execute(
            'SELECT * FROM price_alerts WHERE user_id = ? ORDER BY created_at DESC',
            (session['user_id'],)
        ).fetchall()
        conn.close()
        for r in rows:
            current = r['current_price']
            target = r['target_price']
            # Progress: how close current price is to target (100% = reached)
            if current > 0 and target > 0 and current >= target:
                diff = current - target
                progress = max(0, min(100, int(100 - (diff / current * 100))))
            else:
                progress = 100
            user_alerts.append({
                'id': r['id'],
                'product_name': r['product_name'],
                'product_image': r['product_image'],
                'source': r['source'],
                'current_price': r['current_price'],
                'target_price': r['target_price'],
                'original_price': r['original_price'],
                'discount': r['discount'],
                'rating': r['rating'],
                'is_active': r['is_active'],
                'is_reached': 1 if current <= target else 0,
                'progress': progress,
                'created_at': r['created_at'],
            })
    return render_template('alerts.html', active='alerts', alerts=user_alerts)


@app.route('/api/alerts', methods=['POST'])
def create_alert():
    """Create a new price alert (AJAX)."""
    if 'user_id' not in session:
        return jsonify({'error': 'Please log in to create alerts.'}), 401

    data = request.get_json()
    if not data:
        return jsonify({'error': 'Invalid request.'}), 400

    product_name = data.get('product_name', '').strip()
    target_price = data.get('target_price', 0)
    current_price = data.get('current_price', 0)
    product_image = data.get('product_image', '')
    source = data.get('source', '')
    original_price = data.get('original_price', 0)
    discount = data.get('discount', '')
    rating = data.get('rating', '')

    if not product_name or not target_price or not current_price:
        return jsonify({'error': 'Product name, current price, and target price are required.'}), 400

    try:
        target_price = float(target_price)
        current_price = float(current_price)
        original_price = float(original_price) if original_price else 0
    except (ValueError, TypeError):
        return jsonify({'error': 'Invalid price values.'}), 400

    if target_price <= 0:
        return jsonify({'error': 'Target price must be greater than 0.'}), 400

    conn = get_db()
    # Check if alert already exists for this product
    existing = conn.execute(
        'SELECT id FROM price_alerts WHERE user_id = ? AND product_name = ?',
        (session['user_id'], product_name)
    ).fetchone()

    if existing:
        # Update existing alert
        conn.execute(
            'UPDATE price_alerts SET target_price = ?, current_price = ?, is_active = 1 WHERE id = ?',
            (target_price, current_price, existing['id'])
        )
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'message': 'Alert updated!', 'alert_id': existing['id']})

    conn.execute(
        '''INSERT INTO price_alerts
           (user_id, product_name, product_image, source, current_price, target_price, original_price, discount, rating)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (session['user_id'], product_name, product_image, source,
         current_price, target_price, original_price, discount, rating)
    )
    conn.commit()
    alert_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]

    # Log the starting price as the first history point
    conn.execute(
        'INSERT INTO price_history (alert_id, price) VALUES (?, ?)',
        (alert_id, current_price)
    )
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'message': 'Alert created!', 'alert_id': alert_id})


@app.route('/api/alerts/<int:alert_id>', methods=['DELETE'])
def delete_alert(alert_id):
    """Delete a price alert."""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    conn = get_db()
    conn.execute(
        'DELETE FROM price_alerts WHERE id = ? AND user_id = ?',
        (alert_id, session['user_id'])
    )
    conn.commit()
    conn.close()
    return jsonify({'success': True})


@app.route('/api/alerts/<int:alert_id>/toggle', methods=['POST'])
def toggle_alert(alert_id):
    """Toggle alert active/paused."""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    conn = get_db()
    alert = conn.execute(
        'SELECT is_active FROM price_alerts WHERE id = ? AND user_id = ?',
        (alert_id, session['user_id'])
    ).fetchone()

    if not alert:
        conn.close()
        return jsonify({'error': 'Alert not found'}), 404

    new_state = 0 if alert['is_active'] else 1
    conn.execute(
        'UPDATE price_alerts SET is_active = ? WHERE id = ?',
        (new_state, alert_id)
    )
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'is_active': new_state})


@app.route('/api/alerts/<int:alert_id>/history', methods=['GET'])
def get_alert_history(alert_id):
    """Return price history points for one alert, for the chart."""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    conn = get_db()
    # Confirm this alert belongs to the current user
    owned = conn.execute(
        'SELECT id, target_price FROM price_alerts WHERE id = ? AND user_id = ?',
        (alert_id, session['user_id'])
    ).fetchone()
    if not owned:
        conn.close()
        return jsonify({'error': 'Alert not found'}), 404

    rows = conn.execute(
        'SELECT price, checked_at FROM price_history WHERE alert_id = ? ORDER BY checked_at ASC',
        (alert_id,)
    ).fetchall()
    conn.close()

    return jsonify({
        'success': True,
        'target_price': owned['target_price'],
        'history': [{'price': r['price'], 'checked_at': r['checked_at']} for r in rows]
    })


@app.route('/api/alerts/<int:alert_id>/check', methods=['POST'])
def check_alert_now(alert_id):
    """Manually trigger a price re-check for one alert (e.g. a 'Check Now' button)."""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    conn = get_db()
    owned = conn.execute(
        'SELECT id FROM price_alerts WHERE id = ? AND user_id = ?',
        (alert_id, session['user_id'])
    ).fetchone()
    conn.close()
    if not owned:
        return jsonify({'error': 'Alert not found'}), 404

    new_price = check_single_alert(alert_id)
    if new_price is None:
        return jsonify({'success': False, 'message': 'Could not fetch a fresh price right now.'}), 200

    return jsonify({'success': True, 'new_price': new_price})


@app.route('/profile')
def profile():
    return render_template('profile.html', active='profile')


if __name__ == '__main__':
    # Only start the scheduler in the actual running process, not the
    # Flask reloader's separate watcher process (avoids double scheduling).
    if os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        start_scheduler()
    app.run(debug=True)