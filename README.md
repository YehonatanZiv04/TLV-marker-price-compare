# השוואת מחירים תל אביב · Tel Aviv Price Compare

A website that tells you which supermarket branch in Tel Aviv is cheapest for **your** shopping list.

You search for products in Hebrew, build a list, and the site ranks 78 branches of 6 chains
(Shufersal, Carrefour, Rami Levy, Yochananof, Tiv Taam, Osher Ad) by the total price of that list.

## Where the prices come from

Israel's Price Transparency Law (חוק שקיפות מחירים) requires supermarket chains to publish
all their prices every day as XML files. This project downloads those official files,
keeps only Tel Aviv branches, and matches the same product across chains by its barcode.

Prices are regular shelf prices. Sales and club deals are not included yet.

## Project layout

| Path | What it is |
|---|---|
| `index.html` | The website (one page, plain HTML + JavaScript, no build step) |
| `data/prices.json` | The prices the website loads, built by the script |
| `scripts/fetch_prices.py` | Downloads the price files and builds `data/prices.json` |
| `raw/` | Downloaded price files (cache, not uploaded to GitHub) |

## How to use it

Requires Python 3.10+ (no extra packages).

Update prices (downloads today's files, takes a few minutes):

```
python scripts/fetch_prices.py
```

Rebuild `data/prices.json` from the last download, without downloading again:

```
python scripts/fetch_prices.py --build-only
```

View the site on your computer:

```
python -m http.server 8123
```

then open http://localhost:8123 in a browser.

## Known gaps

- Victory's price portal had no files when this was built, so Victory isn't included.
- Fruit and vegetables sold by weight use chain-specific codes and can't be matched across chains.
- Promotions (PromoFull files) are not applied.
