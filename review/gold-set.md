# Style gold set

These are the examples the code-smell reviewer must get right before anyone trusts its flags, and it gets tested on them again whenever the house rules in [reviewer-brief.md](reviewer-brief.md) change. Every example is a short docstring, comment or stretch of code written for this file, modelled on the kinds of mistakes reviews keep finding in real code.

- **pass:** the reviewer has to leave it alone.
- **fail:** the reviewer has to flag it, for the reason the example gives.
- **unruled:** the maintainer hasn't decided on these yet, so they don't count toward the score, and the reviewer's answer on each one gets reported for the maintainer to rule on. This list is empty at the moment.

When the maintainer overrules the reviewer, add an example for that call, so the next run catches the same mistake. A repo can keep a gold set of its own in this format and point `plainspoken-gold-eval` at it with `gold_set` under `[review]` in its `.readability.toml`.

Each example gets an H3 heading `ID · expect · kind`, its code in a fenced block and a **Why** line under that.

## Pass

### P01 · pass · docstring

```python
def write_excel_csv(rows: list[list[str]], path: Path) -> None:
    """Write the rows as CSV, putting a byte order mark first so Excel reads the file as UTF-8.

    Without the mark, Excel on Windows reads the file in the local code page, and a customer
    called "Zoë" shows up as "ZoÃ«".
    """
```

**Why:** a command comes first, then a single sentence gives the reason along with the garbled name a reader would recognize.

### P02 · pass · docstring

```python
def list_late_orders(orders: list[shop.Order], today: date) -> list[dict]:
    """Return one row per customer with a late order, holding their email and the order numbers.

    A customer can have several late orders, so their orders share one row.
    """
```

**Why:** it says in a full sentence what comes back, then the next sentence covers the one thing a reader wouldn't guess.

### P03 · pass · docstring

```python
def send(settings: Settings, ...) -> int:
    """Check the mailing list and the template, then pass the sending to _send_batches.

    Nobody on the list gets a message until a test send to the team inbox has gone out from the
    same template. It returns 0 once every batch is out, 1 if a batch failed and 2 if a check
    stopped the send.
    """
```

**Why:** a command, one sentence on why, and the exit codes written out as a sentence.

### P04 · pass · docstring

```python
def build_preview(order: Order, fonts: Path, output: Path) -> Path:
    """Render the order's labels to a PDF at PRINT_ROOT/previews/<order number>.pdf.

    An older preview for the same order gets deleted first, so a customer never approves a label
    the printer won't print.
    """
```

**Why:** the reason ("so a customer never approves a label the printer won't print") is what the code itself can't tell you.

### P05 · pass · docstring

```python
def describe_count(total: int, noun: str) -> str:
    """Return "1 order" or "3 orders", whichever the total calls for."""
```

**Why:** one line is enough for a function this small, and the two examples show what it does quicker than any description.

### P06 · pass · step comment

```python
# 2. Charge the cards for this week's boxes first, so nothing gets packed for a card that bounced.
```

**Why:** one numbered sentence, and the reason rides along as a clause.

### P07 · pass · comment

```python
# A store with no report yet starts from its opening day, so its first sales still get counted.
report_start = store.get("report_start") or store["opened_on"]
```

**Why:** it says why the line is there, which the code on its own doesn't.

### P08 · pass · names

```python
for order in orders:
    ...
except ValueError as error:
    warn(f"labels: {error}")
```

**Why:** each name tells you what it holds.

### P09 · pass · f-string

```python
gift_note = " (gift wrapped)" if order.gift else ""
show(f"labels: printing order {order.number} for {order.city}{gift_note}")
```

**Why:** the condition is named first, and only the name goes in the string.

### P10 · pass · docstring

```python
def find_oldest_tickets(root: Path) -> dict[str, float]:
    """Read each team's folder under tickets/ and return how old its oldest open ticket is.

    It looks at file times alone, without opening or moving a ticket, and it leaves out hidden
    folders and the closed/ folder.
    """
```

**Why:** what the function reads and what it skips sit together in one sentence, joined by an `-ing` clause and an `and`, where a miss chops them into short restarts on "It".

### P11 · pass · comment

```python
# The low-stock check sits in a try block of its own, so a broken supplier feed can't stop the
# order run, and tests can choose the stock levels because they're passed in.
```

**Why:** `so` and `because` tie each cause to its effect, and the small words you'd hear in speech (`block`, `run`, `can`) are all still there.

## Fail

### F01 · fail · docstring

```python
"""csv.writer plus a BOM in front. Excel on Windows reads a CSV in the local code page unless
the BOM is there, so "Zoë" came out as "ZoÃ«" in the 2026-03-09 export."""
```

**Why:** it starts with a fragment instead of a full sentence.

### F02 · fail · docstring

```python
"""Excel on Windows reads a CSV in the local code page unless a BOM comes first in the file,
so the 2026-03-09 export turned every "Zoë" into "ZoÃ«" and the wrong names went to the
label printer before anyone saw them.

This writes the rows with csv.writer and puts the BOM in front. LibreOffice doesn't need the
BOM and skips over it, so the same file opens fine there too.
"""
```

**Why:** too dense, because the reader has to wade through the backstory before learning what the function does.

### F03 · fail · docstring

```python
"""Check the mailing list and the template, then pass the sending to _send_batches.

Returns 0 sent, 1 failed, 2 stopped.
"""
```

**Why:** "Returns 0 sent, 1 failed, 2 stopped" is shorthand, and the sentence version reads "It returns 0 once every batch is out, 1 if a batch failed and 2 if a check stopped the send."

### F04 · fail · docstring

```python
"""Render the preview.

Args:
    order: The order.
    fonts: Fonts folder.
    output: Output path.

Returns:
    The PDF's path.
"""
```

**Why:** the Args block says what the signature already says, and nothing explains why the preview exists.

### F05 · fail · docstring

```python
"""Go through the orders, keep each late order's email in a set, then return how big the set is."""
```

**Why:** it walks through the code step by step, when it ought to name the number it gives back and the reason anyone wants it.

### F06 · fail · docstring

```python
"""Try to write the CSV so that Excel opens it as UTF-8, which should keep the accents intact."""
```

**Why:** the docstring hedges twice ("should", "try to"), and the function really does write the BOM, so it can say so.

### F07 · fail · step comment

```python
# 2. Charge the cards for this week's boxes first. If a charge fails, that box stays off the
# packing list, because packing a box nobody paid for means unpacking it again by hand.
```

**Why:** a step this long needs cutting to one sentence, with the reason as a clause (P06).

### F08 · fail · comment

```python
# write the invoice
invoices.write_pdf(output_dir / "invoice.pdf", invoice)
```

**Why:** it repeats what the line below it does.

### F09 · fail · names

```python
for o in orders:
    ...
except ValueError as e:
    warn(f"labels: {e}")
```

**Why:** `o` and `e` tell the reader nothing.

### F10 · fail · names

```python
inv = invoices.load(ord_dir / "invoice.json", {"pay_by": None, "lines": []})
tell = lambda m: invoices.log(shop, m)
```

**Why:** `inv` and `ord_dir` are abbreviations nobody outside the project would know, and a named lambda belongs in a `def`. The `"pay_by"` and `"lines"` keys are saved in the file, so they keep their names.

### F11 · fail · f-string

```python
show(f"labels: printing order {(order.number or 'draft')[:6]}"
     f"{' for pickup, so it gets no shipping label' if order.pickup else ''}")
```

**Why:** the string hides two conditions, and each one should be named before it goes in.

### F12 · fail · docstring

```python
"""This is csv.writer, except the file starts with a BOM.

Excel on Windows reads a CSV in the local code page unless the BOM is there, which is why the
2026-03-09 export printed "ZoÃ«" on every label meant for "Zoë". LibreOffice was fine, since it
reads the file as UTF-8 either way and the BOM doesn't bother it.
"""
```

**Why:** there's no command at the start, and the backstory goes on for a while before the reader learns what the function does.

### F13 · fail · docstring

```python
"""Picture this as the air traffic controller. Nothing takes off while the list is empty, the
template has a broken link or another send is still in the air, and no customer hears a thing
until a test send to the team inbox has come down safely.

Once the runway is clear, _send_batches flies the plane, and the tower hands back 0 when every
plane is up, 1 when one went down and 2 when it kept them all on the ground.
"""
```

**Why:** a picture stands in for the plain explanation, and the docstring runs long.

### F14 · fail · docstring

```python
def find_oldest_tickets(root: Path) -> dict[str, float]:
    """Read each team's folder under tickets/ and return its oldest open ticket's age.

    MAX_AGE_HOURS = 48 is new. It only looks at file times. It never opens or moves a ticket.
    """
```

**Why:** `docstring-voice`. `MAX_AGE_HOURS = 48 is new.` is changelog shorthand, and `It only looks at file times. It never opens or moves a ticket.` restarts on "It" twice where one joined sentence would do (P10).

### F15 · fail · docstring

```python
def warn_on_low_stock(shelves: Path) -> None:
    """Warn when any shelf drops below its reorder level.

    SUPPLIERS gains "millhouse", and the stock check has its own try, with tests picking the levels.
    """
```

**Why:** `docstring-voice`. `gains` is a changelog verb, and the clipped clause `has its own try, with tests picking the levels` leaves out `block` and `can` (P11).

## Unruled

No examples yet.
