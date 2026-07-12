from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager
from selenium.common.exceptions import TimeoutException, NoSuchElementException
import time
from urllib.parse import quote_plus


def get_driver():
    options = Options()

    # Headless browser
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()),
        options=options
    )

    driver.set_page_load_timeout(20)
    return driver


def safe_text(element):
    try:
        return element.text.strip()
    except Exception:
        return ""


def safe_attr(element, attr):
    try:
        return element.get_attribute(attr)
    except Exception:
        return ""


def scrape_amazon(query, limit=5):
    results = []
    try:
        driver = get_driver()

        url = f"https://www.amazon.in/s?k={quote_plus(query)}"
        driver.get(url)

        time.sleep(3)

        products = driver.find_elements(By.CSS_SELECTOR, "div[data-component-type='s-search-result']")

        for product in products[:limit]:
            try:
                name = safe_text(
                    product.find_element(By.CSS_SELECTOR, "h2 span")
                )

                try:
                    price = safe_text(
                        product.find_element(By.CSS_SELECTOR, ".a-price-whole")
                    )
                    price = f"₹{price}"
                except:
                    price = "N/A"

                try:
                    image = product.find_element(
                        By.CSS_SELECTOR,
                        "img.s-image"
                    ).get_attribute("src")
                except:
                    image = ""

                try:
                    link = product.find_element(
                        By.CSS_SELECTOR,
                        "h2 a"
                    ).get_attribute("href")
                except:
                    link = url

                results.append({
                    "name": name,
                    "price": price,
                    "image": image,
                    "link": link,
                    "source": "Amazon"
                })

            except Exception:
                continue

        driver.quit()

    except Exception as e:
        print("Amazon scraper:", e)

    return results
def scrape_flipkart(query, limit=5):
    results = []

    driver = None

    try:
        driver = get_driver()

        url = f"https://www.flipkart.com/search?q={quote_plus(query)}"
        driver.get(url)

        time.sleep(3)

        products = driver.find_elements(By.CSS_SELECTOR, "div.tUxRFH")

        for product in products[:limit]:
            try:
                try:
                    name = product.find_element(By.CSS_SELECTOR, "div.KzDlHZ").text
                except:
                    continue

                try:
                    price = product.find_element(By.CSS_SELECTOR, "div.Nx9bqj").text
                except:
                    price = "N/A"

                try:
                    image = product.find_element(By.TAG_NAME, "img").get_attribute("src")
                except:
                    image = ""

                try:
                    link = product.find_element(By.TAG_NAME, "a").get_attribute("href")
                except:
                    link = url

                results.append({
                    "name": name,
                    "price": price,
                    "image": image,
                    "link": link,
                    "source": "Flipkart"
                })

            except Exception:
                continue

    except Exception as e:
        print("Flipkart scraper:", e)

    finally:
        if driver:
            driver.quit()

    return results
def scrape_myntra(query, limit=5):
    results = []

    driver = None

    try:
        driver = get_driver()

        url = f"https://www.myntra.com/{quote_plus(query)}"
        driver.get(url)

        time.sleep(4)

        products = driver.find_elements(By.CSS_SELECTOR, "li.product-base")

        for product in products[:limit]:
            try:
                try:
                    name = product.find_element(By.CSS_SELECTOR, "h4.product-product").text
                except:
                    continue

                try:
                    brand = product.find_element(By.CSS_SELECTOR, "h3.product-brand").text
                    name = f"{brand} {name}"
                except:
                    pass

                try:
                    price = product.find_element(By.CSS_SELECTOR, "span.product-discountedPrice").text
                except:
                    try:
                        price = product.find_element(By.CSS_SELECTOR, "span.product-strike").text
                    except:
                        price = "N/A"

                try:
                    image = product.find_element(By.TAG_NAME, "img").get_attribute("src")
                except:
                    image = ""

                try:
                    link = product.find_element(By.TAG_NAME, "a").get_attribute("href")
                except:
                    link = url

                results.append({
                    "name": name,
                    "price": price,
                    "image": image,
                    "link": link,
                    "source": "Myntra"
                })

            except Exception:
                continue

    except Exception as e:
        print("Myntra scraper:", e)

    finally:
        if driver:
            driver.quit()

    return results