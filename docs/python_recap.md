# Python recap for a .NET developer

A short tour of the Python and Django idioms used in this repo. Every example is copied
from the current code, so you can open the file and read it in context.

## `from __future__ import annotations`

Put this first when type hints mention Django classes; Python then stores the hints as text.
`apps/catalog/search.py`:
```python
from __future__ import annotations

import operator
from dataclasses import dataclass
```
.NET comparison: like `#nullable enable`, a file-level switch that changes how the compiler reads the file.

## Type hints and mypy

Hints are optional at run time, but `mypy` checks them; `str | None` means "a string or None".
`apps/inventory/services.py`:
```python
def _lock_variant(variant: ProductVariant) -> ProductVariant:
    """Lock and reload a variant inside a transaction (ADR D43, point 2)."""
    return ProductVariant.objects.select_for_update().get(pk=variant.pk)
```
.NET comparison: C# nullable reference types plus a compiler check, but Python does not enforce hints when the code runs.

## `@dataclass(frozen=True)`

A dataclass writes `__init__`, `__repr__` and equality for you; `frozen=True` makes it read-only.
`apps/catalog/search.py`:
```python
@dataclass(frozen=True)
class SearchHit:
    """One matching product and its relevance score (higher is better)."""

    product_id: int
    score: float
```
.NET comparison: a `record` with init-only properties, without writing the constructor.

## Protocol (structural typing)

A `Protocol` describes what a caller needs; any class with a matching method fits, even without inheriting from it.
`apps/catalog/search.py`:
```python
class SearchBackend(Protocol):
    """What the storefront needs from a search engine."""

    def search(self, query: str, limit: int = SEARCH_CANDIDATE_LIMIT) -> list[SearchHit]: ...
```
.NET comparison: an interface, except the class does not have to declare that it implements it; the shape alone is enough.

## `*` unpacking

`[*items, last]` builds a new list from the items plus one more value.
`apps/catalog/search.py`:
```python
    # "aata & atta:*" means every word must match and the last one may be a
    # prefix, so "nes" finds "nestle".
    return " & ".join([*words[:-1], words[-1] + ":*"])
```
.NET comparison: collection expressions such as `[.. words[..^1], last]`.

## `getattr` with a default

`getattr(obj, "name", default)` returns the default instead of raising when the attribute is missing.
`apps/catalog/search.py`:
```python
def get_search_backend() -> SearchBackend:
    """Build the backend named in settings, or the PostgreSQL one by default."""
    # getattr keeps the default when the setting is absent.
    path = getattr(settings, "SEARCH_BACKEND", DEFAULT_SEARCH_BACKEND)
```
.NET comparison: `obj?.Name ?? fallback`, but it also works when the property does not exist at all.

## List comprehensions

A comprehension builds a list in one line; read it from the `for` outwards.
`apps/catalog/search.py`:
```python
        # An annotation is invisible to mypy, so read the score through Any.
        return [SearchHit(product_id=row.pk, score=float(cast(Any, row).score)) for row in ranked]
```
.NET comparison: a LINQ `Select(...).ToList()`.

## `reduce` with `operator.or_`

`reduce` folds a list into one value with a two-argument function; `operator.or_` means `|`.
`apps/catalog/search.py`:
```python
        # reduce folds the list into one condition: q1 | q2 | q3 ...
        qs = qs.filter(reduce(operator.or_, conditions))
```
.NET comparison: `conditions.Aggregate((left, right) => left | right)`.

## Q objects and ORM annotations

`annotate` adds a computed column; `Q` objects build a WHERE clause that can be combined with `|` (OR) before `filter`.
`apps/catalog/search.py`:
```python
        qs = Product.objects.annotate(
            search_rank=SearchRank(vector, search_query, normalization=32),
            name_similarity=TrigramWordSimilarity(text, "name_en"),
            brand_similarity=TrigramWordSimilarity(text, "brand__name"),
            keyword_similarity=TrigramWordSimilarity(text, "search_keywords"),
        )
```
.NET comparison: Entity Framework's `Select` plus a predicate composed with `Expression.OrElse`.

## `transaction.atomic` and `select_for_update`

`with transaction.atomic():` wraps everything inside in one transaction; `select_for_update()` adds `FOR UPDATE` so another transaction waits.
`apps/inventory/services.py`:
```python
    with transaction.atomic():
        locked = _lock_variant(variant)
```
.NET comparison: `using (var scope = new TransactionScope())` plus a row lock hint.

## Decimal for money

Money is `Decimal`, never `float`; `quantize` rounds to fixed places and `ROUND_HALF_UP` decides halves.
`apps/catalog/services.py`:
```python
def round_money(amount: Decimal) -> Decimal:
    """Round to whole paise (two decimals), with halves going up."""
    return amount.quantize(PAISE, rounding=ROUND_HALF_UP)
```
.NET comparison: `decimal.Round(value, 2, MidpointRounding.AwayFromZero)`.

## pytest fixtures and `@pytest.mark.django_db`

A fixture is a function pytest runs for the test and passes in by name; `django_db` gives the test a database that is rolled back.
`apps/catalog/tests/conftest.py`:
```python
@pytest.fixture(autouse=True)
def _media_root_on_tmp_path(tmp_path, settings):
    # Point MEDIA_ROOT at pytest's tmp_path so tests never touch the real media/ folder.
    settings.MEDIA_ROOT = tmp_path
```
`apps/catalog/tests/test_search.py`:
```python
@pytest.mark.django_db
def test_search_finds_by_name_en() -> None:
    product_id = _make_product("Parle-G Biscuits")
    assert _search_ids("parle") == [product_id]
```
.NET comparison: xUnit fixtures and `IAsyncLifetime`, but a fixture is found by argument name instead of an interface.

## factory_boy

A factory creates and saves a model with defaults; `Sequence` gives each object a unique number so unique fields do not collide.
`apps/catalog/tests/factories.py`:
```python
class BrandFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Brand

    # Sequence gives each new object a unique number n.
    name = factory.Sequence(lambda n: f"Brand {n}")
    slug = factory.Sequence(lambda n: f"brand-{n}")
```
.NET comparison: an object mother or test-data builder that inserts the row for you.

## Settings overrides in tests

The `settings` fixture changes one Django setting for one test and restores it afterwards.
`apps/catalog/tests/test_search.py`:
```python
def test_get_search_backend_uses_setting(settings) -> None:
    settings.SEARCH_BACKEND = "apps.catalog.tests.test_search.FakeSearchBackend"
    backend = get_search_backend()
    assert isinstance(backend, FakeSearchBackend)
    assert backend.search("anything") == [SearchHit(product_id=1, score=1.0)]
```
.NET comparison: `builder.ConfigureAppConfiguration` in an integration test, but scoped to a single test.

## `transaction.on_commit` with a nested function

`transaction.on_commit(fn)` runs `fn` only after the database transaction commits, so a
rolled-back order never sends a message. Use a nested `def` when the callback needs several
values: a `lambda` looks its variables up when it runs, so a lambda made inside a loop would see
the loop's last value. `apps/orders/services.py`:
```python
def _register_notices(order_id: int, events: tuple[str, ...]) -> None:
    """Send these order events after the current transaction commits (D69)."""

    # Do not use a bare lambda inside a loop here: a lambda looks up its
    # variables when it runs, so every callback would send the loop's last
    # event. A nested function binds the whole tuple now, which avoids that.
    def send_notices() -> None:
        for event in events:
            notify_order_event(order_id, event)

    transaction.on_commit(send_notices)
```
.NET comparison: `TransactionScope.TransactionCompleted` plus a local function, instead of a
closure that captures a loop variable by reference.

## `functools.cache` for a value built once

`@functools.cache` remembers the first result of a function that takes no arguments, so an
expensive value is made once per process and reused. Here it keeps one real password hash so an
unknown login still pays the hashing cost. `apps/accounts/passwords.py`:
```python
@functools.cache
def _dummy_password_hash() -> str:
    """A real encoded password, made once, for identifiers that find nobody."""

    # functools.cache remembers the first result, so the hash is made on the
    # first unknown login and reused afterwards.
    return make_password("dummy-password-for-timing")
```
.NET comparison: a `static readonly Lazy<string>` field, but with no field declaration.

## `cache.add` then `cache.incr` for a counter that expires

`cache.add(key, 0, seconds)` writes the key only when it is missing, and `cache.incr(key)` adds
one. Together they start a fixed window at the first failure: later failures do not extend it.
`apps/accounts/passwords.py`:
```python
def _record_failure(key: str) -> None:
    """Count one wrong try and start the fifteen-minute window if needed."""
    # add() only sets the key when it is missing, so the lock starts at the
    # first failure and the later failures do not extend it.
    cache.add(key, 0, LOGIN_LOCK_SECONDS)
    cache.incr(key)
```
.NET comparison: `IMemoryCache.GetOrCreate` with an absolute expiration, plus an atomic increment.

## `Paginator.get_page` and a bad page number

`Paginator(...).get_page(value)` always returns a real page: a missing, non-numeric, zero or
too-large page number is clamped to the first or last page instead of raising. That is why the
order list needs no `try/except`. `apps/orders/views.py`:
```python
    # get_page turns a bad or too-large page number into a valid page by itself.
    page_obj = Paginator(list_user_order_rows(user), ORDER_LIST_PAGE_SIZE).get_page(
        request.GET.get("page")
    )
```
.NET comparison: `Skip`/`Take` with the page number clamped by hand; here the clamp is built in.

## `TextChoices` and its `.values` / `.label`

`TextChoices` is a small enum whose members are strings, so they can be stored or compared
directly. `.values` is the list of stored strings and `Capability(value).label` reads the
human label back. `apps/accounts/capabilities.py`:
```python
class Capability(TextChoices):
    VIEW_ORDERS = "VIEW_ORDERS", "View orders"
    STOCK_WRITE = "STOCK_WRITE", "Receive, adjust, count or damage stock"
```
and the matrix uses `Capability(capability).label` for a row heading.
.NET comparison: an `enum` with `[Description]` attributes, plus a lookup dictionary built for you.

## `frozenset` for a set that never changes

A `frozenset` is an immutable set: it has no `add`, so nobody can change a module-level default
by accident, and `in` is a constant-time lookup. `apps/accounts/capabilities.py`:
```python
DEFAULTS: dict[str, frozenset[str]] = {
    ROLE_OWNER: frozenset(Capability.values),
    ROLE_PACKER: frozenset({Capability.VIEW_ORDERS, Capability.START_PACKING}),
}
```
.NET comparison: `IReadOnlySet<T>` built once, instead of a mutable `HashSet<T>` field.

## A dictionary keyed by a tuple, with `.get(key, fallback)`

A tuple is hashable, so `(role, capability)` can be a dictionary key. `dict.get(key, fallback)`
returns the stored value or the fallback when the key is absent, which is exactly what "a missing
row means use the default" needs. `apps/accounts/admin.py`:
```python
stored = {(row.role, row.capability): row.allowed for row in RoleCapability.objects.all()}
allowed = stored.get((role, capability), default_allowed(role, capability))
```
.NET comparison: a `Dictionary<(string, string), bool>` plus `TryGetValue` and a default.

## `Mapping` as a read-only dictionary parameter

`Mapping[str, bool]` promises only that the argument can be read like a dictionary, so the caller
may pass a plain `dict` but the function cannot change it. `apps/accounts/capability_services.py`:
```python
def set_role_capabilities(
    actor: User | None,
    role: str,
    changes: Mapping[str, bool],
) -> list[str]:
```
.NET comparison: an `IReadOnlyDictionary<string, bool>` parameter instead of `Dictionary`.

## `cast(Any, super())` inside a plain mixin

A mixin has no base class of its own, so `super().has_view_permission(...)` confuses mypy even
though the class is combined with `ModelAdmin` at run time. `cast(Any, ...)` tells mypy "trust me,
this object has that method". `apps/catalog/admin.py`:
```python
base = cast(Any, super())
return has_capability(request.user, Capability.EXPORT_CSV) or base.has_view_permission(request, obj)
```
.NET comparison: a cast to a base interface where the compiler cannot see the inheritance.

Slice 39b: `right in Capability.values` checks whether a string is one of a `TextChoices` class's values,
so one tuple can hold either a capability or a Django permission name (`apps/inventory/admin.py`, `_allowed`).
.NET comparison: `Enum.IsDefined` before choosing which check to run.

## New in Slice 42a

- `grouped.setdefault(row.collected_by_id, []).append(row)` adds a row to the list of a key and creates that list the first time; .NET comparison: `dict[key] ??= new List<T>();`.
- `sorted(totals.values(), key=lambda total: total.sku_code)` puts a block of rows in a fixed order; .NET comparison: `values.OrderBy(t => t.SkuCode)`.
- `datetime.combine(day, time.min, tzinfo=shop_zone)` is the first moment of a day in the shop's time zone, and the day after it is the end of that day; .NET comparison: `day.ToDateTime(TimeOnly.MinValue, zone)`.
- `sum((row.amount for row in rows), Decimal("0.00"))` adds money with a start value, so an empty list gives zero instead of an error; .NET comparison: `rows.Sum(x => x.Amount, 0m)`.
- `PermissionError` is a built-in exception, so the staff services subclass it instead of inventing a new base class; .NET comparison: `UnauthorizedAccessException`.

## New in Slice 42b

- `staff_required(Capability.X)` is a decorator factory: it takes the right, returns a decorator, and that decorator returns the wrapped view; .NET comparison: an authorization filter attribute written by hand.
- `@wraps(view)` copies the wrapped view's name and docstring onto the wrapper, so Django and a failed test show the real view name; .NET comparison: keeping the method name when building a delegate wrapper.
- `Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]` is the type of a decorator that keeps a view's shape; `...` means "any arguments"; .NET comparison: a `Func<Func<..., HttpResponse>, Func<..., HttpResponse>>`.
- `forms.DecimalField(min_value=Decimal("0.01"))` refuses a zero or negative amount before the service runs; .NET comparison: a `[Range]` validation attribute.
- `f"₹{value:.2f}"` formats money to two places inside an f-string; .NET comparison: `value.ToString("F2")`.

## New in Slice 42c
- `promised_delivery_date__lte=day` keeps an overdue order on the list, and `refund_is_stuck` compares `last_attempt_at` with `now - REFUND_STUCK_AFTER`; .NET comparison: `x <= day` and `x < DateTime.Now - TimeSpan.FromMinutes(30)`.
- The confirm form's inline `onsubmit` disables its submit button after the first click; .NET comparison: a client-side `OnClientClick` guard that is only convenience, never the server rule.

## New in Slice 43
- `sum((row[key] for row in rows), ZERO)` adds one money column with a `Decimal` start value, so an empty invoice gives 0.00 instead of an `int`; .NET comparison: `rows.Sum(r => r[key])` with a `0m` seed (`apps/orders/invoices.py`, `_sum`).
- `buckets.setdefault(rate, [ZERO, ZERO, ZERO])` creates a row's running totals the first time its GST rate is seen; .NET comparison: `if (!map.TryGetValue(...)) map[rate] = new List<decimal>{0m, 0m, 0m};` (`apps/orders/invoice_pdf.py`, `_summary_rows`).
- `"".join(char if 32 <= ord(char) < 127 else "?" for char in text)` turns any string into text a built-in PDF font can draw; `ord` gives a character's code point; .NET comparison: `(char)c` and `char.IsControl`, then `string.Concat` (`pdf_text`).
- `Paragraph(escape(pdf_text(text)), style)` is escaped AFTER being made safe, because reportlab reads a little XML in a paragraph and an `&` in a shop name would break the page; .NET comparison: `SecurityElement.Escape` before handing text to a markup renderer.
- `Invoice.objects.filter(order=order).first()` reads across the reverse one-to-one without raising, where `order.invoice` would raise `Invoice.DoesNotExist`; .NET comparison: a `FirstOrDefault()` instead of a required navigation property.
- `Order.objects.filter(status__in=..., invoice__isnull=True)` finds rows with no related row at all; .NET comparison: a `LEFT JOIN ... WHERE other.Id IS NULL` written as a navigation filter.
- A `pytest` fixture in `apps/orders/tests/conftest.py` with `autouse=True` runs before every test in that folder without being imported, which is how the shop details a scanned invoice needs are filled once; .NET comparison: a test-setup base class, but chosen by folder instead of inheritance.
- `decimal` money is printed with `f"{value:g}"` for a quantity (2.000 becomes 2) and `f"Rs. {value:.2f}"` for an amount; .NET comparison: `ToString("G")` and `ToString("F2")`.

## New in Slice 44a

- `models.Q(code=Upper(models.F("code")))` is a check constraint that compares a column with a
  database function of itself, so the database refuses a lower-case code whatever wrote the row;
  `Upper` comes from `django.db.models.functions`. .NET comparison: `CHECK (Code = UPPER(Code))` in
  the table definition (`apps/promotions/models.py`).
- `select_for_update()` inside `evaluate_coupon` locks the coupon row until the caller's transaction
  ends, and `for_update=False` keeps an ordinary read on a page that only shows a price; see the
  section above. Two checkouts of one coupon therefore take turns (`apps/promotions/rules.py`).
- `@dataclass(frozen=True)` with defaults gives a small read-only result whose `Decimal` fields can be
  compared without a guard; `ZERO` is a module constant, so every refused result carries the same
  `Decimal("0.00")` (`CouponResult`).
- `str(MESSAGES[reason]) % params` fills a translated message: `gettext_lazy` returns a lazy proxy
  and `%` works on it, but `str()` first makes the type plain so mypy and the tests see a string
  (`apps/promotions/rules.py`, `_refusal`).
- `dict.fromkeys(AUDITED_COUPON_FIELDS)` builds the "old" snapshot of a brand-new row: every key is
  present with `None`, which is exactly what `record_change` needs so it can compare like with like
  (`apps/promotions/admin.py`).
- `Count("redemptions", filter=Q(redemptions__released_at__isnull=True))` counts only the matching
  related rows inside the list query, so the column costs one query for the whole page; .NET
  comparison: a `COUNT(CASE WHEN ... END)` in the projection.
- `@pytest.mark.parametrize` with a list of statuses runs one test case per value, so "one test per
  order status" stays one readable function and still counts twelve cases (`test_coupon_rules.py`).

## New in Slice 44b-1

- A pure helper that must not lose a paisa: `_allocate_discount(grosses, discount)` gives every line
  `round_money(discount * gross / total)` and lets the last line with a value take
  `discount - allocated`, so the shares always add up exactly. .NET comparison: a `for` loop that
  accumulates `decimal` and assigns the remainder to the final item (`apps/orders/invoices.py`).
- `max(index for index, gross in enumerate(grosses) if gross > ZERO)` finds the last index that
  matters without building a list; `enumerate` gives the index and the value together. .NET
  comparison: `Array.FindLastIndex(grosses, g => g > 0m)`.
- `zip(items, shares, strict=True)` pairs the lines with their shares and raises instead of quietly
  shortening if the two lists ever differ in length; .NET comparison: a `for` with a length check or
  `Zip` plus a guard.
- `sum(grosses, ZERO)` starts the addition at a `Decimal`, so an empty list gives `0.00` rather than
  the `int` 0; the second argument is the start value, as in .NET's `Enumerable.Aggregate(0m, ...)`.
- A `CheckConstraint` can use a regular expression: `models.Q(code__regex=r"^[A-Z0-9-]{4,20}$")`
  becomes `code ~ '...'` in PostgreSQL, so a queryset `update()` cannot store a code the checkout
  would never find (`Coupon.Meta.constraints`, name `coupon_code_format`).
- `with pytest.raises(IntegrityError), transaction.atomic():` wraps a write that the database must
  refuse: the inner `atomic()` saves the test's outer transaction from being marked broken by the
  failed statement. .NET comparison: catching a `SqlException` inside a savepoint.
- A template compares a `Decimal` directly: `{% if invoice.discount_total %}` is false for
  `0.00`, so the discount block disappears for an invoice without a coupon (`staff/invoice.html`).
- A test can prove a rollback by raising after a write: monkeypatching `reverse_order_charge` to
  raise inside the cancel proves the coupon release and the cancel are one transaction
  (`test_coupon_release.py`).

## New in Slice 44b-1b

- `exact.quantize(PAISE, rounding=ROUND_FLOOR)` rounds a `Decimal` **down** to the paisa, so
  2.3099 becomes 2.30 where the project's usual `round_money` (half-up) gives 2.31. Rounding each
  line down is what keeps its share inside its own value; .NET comparison:
  `Math.Floor(value * 100) / 100`, or `decimal.Floor` after scaling (`apps/orders/invoices.py`,
  `_allocate_discount`).
- `sorted(range(len(grosses)), key=lambda index: (-fractions[index], index))` sorts a key that has
  two parts: the largest fraction first (the minus sign reverses the order) and, when two fractions
  are equal, the earlier line. Python compares the tuple left to right, so only a tie ever reaches
  the second part; .NET comparison: `OrderByDescending(i => fractions[i]).ThenBy(i => i)`.
- `int((capped - sum(floors, ZERO)) / PAISE)` turns "how many paise are left" into a whole number: the
  discount and the floors are both multiples of 0.01, so the division is exact and `int` only drops
  the trailing `.0`; .NET comparison: `(int)((capped - floors.Sum()) / 0.01m)`.
- The leftover paise are handed out in a loop that stops at `given >= leftover` and skips a line with
  no fraction, which is why a line whose exact share was already whole never grows; the same
  guarantee is checked by a 20,000-case random property test (`test_invoice_discount_allocation.py`).

## New in Slice 44b-2

- A function can return two values at once by returning a **tuple**: `_coupon_state` ends with
  `return result, result.code`, and the caller writes `coupon, coupon_code = _coupon_state(...)`.
  The hint `tuple[CouponResult | None, str]` says the first value may be missing. .NET comparison:
  a method returning `(CouponResult? result, string code)` and deconstructed at the call site
  (`apps/orders/views.py`).
- `request.session.pop("checkout_coupon", None)` removes a session key and, unlike `del`, does not
  raise when the key is absent; the second argument is the default, exactly like
  `Dictionary.Remove` returning `false` instead of throwing. The session is saved at the end of the
  request, so no `save()` call is needed (`.NET`: a `Remove` on a cache entry).
- A translatable sentence with a value uses a **named placeholder** and a dict:
  `str(_("Coupon %(code)s applied.") % {"code": code})`. Named placeholders survive translation,
  because a translator may move the word; `%` with a dict is the old-style formatting Python has had
  since 2.x. .NET comparison: `string.Format("Coupon {0} applied.", code)`
  (`apps/orders/presentation.py`).
- `int(raw_address)` raises `ValueError` for "abc" and `TypeError` for `None`, so one
  `except (TypeError, ValueError):` covers both; `address: int | None = ...` then holds the answer.
  .NET comparison: `int.TryParse` written by hand (`apps/orders/views.py`, `_posted_form`).
- The same form class builds two different things: `CheckoutForm(request.POST)` is **bound** and
  validates (so it can show field errors), while `CheckoutForm(initial={...})` is **unbound** and
  never validates; it only fills the widgets with values. The coupon re-render uses the unbound
  form on purpose, so a posted value that would fail validation never shows an error
  (`apps/orders/views.py`).
- A template compares a `Decimal` directly and reads a dict by attribute: `{% if totals.discount_total > 0 %}`
  hides a zero discount, because Django resolves `totals.discount_total` as `totals["discount_total"]`
  first (`templates/orders/_checkout_summary.html`).

## New in Slice 44c
- A model **property** is read by a template exactly like a field: `banner.is_external` is a
  `@property` returning `self.link_url.startswith("https://")`, and `home.html` uses it to decide
  the `rel` attribute. A property is computed on every read, never stored, so it cannot go stale
  (`apps/promotions/models.py`). .NET comparison: a get-only property
  (`public bool IsExternal => LinkUrl.StartsWith("https://");`).
- A row that is about to be deleted keeps its primary key **until the delete runs**: Django's
  `Model.delete()` sets `pk` to `None` afterwards, so `FeaturedProductAdmin.delete_model` writes the
  `FEATURED_REMOVE` audit row *before* `super().delete_model(...)`. The admin's own
  `transaction.atomic()` makes the audit row and the delete succeed or fail together
  (`apps/promotions/admin.py`). .NET comparison: writing the log entry before calling
  `DbSet.Remove` inside one `TransactionScope`.
- A **conditional wrapper** in a template: the opening and closing tags each sit in their own
  `{% if banner.link_url %}`, so the same markup is one link for a linked banner and a plain `<div>`
  otherwise, with no duplicated `<img>` and no JavaScript (`templates/storefront/home.html`).
- A file name is made safe by throwing the original away: `banner_image_upload_path` keeps only
  `Path(filename).suffix.lower()` and a `uuid4().hex`, so a Hindi name, a space or `../` in the
  uploaded name never reaches the disk path (`apps/promotions/models.py`). .NET comparison:
  `Guid.NewGuid().ToString("N") + Path.GetExtension(name).ToLowerInvariant()`.
- A validator that raises a message **keyed to a field** is written as
  `raise ValidationError({"link_url": error.messages}) from None`; the admin then prints the
  sentence beside that input. `from None` hides the inner exception from the traceback, which is
  what you want for an expected refusal (`apps/promotions/models.py`, `Banner.clean`).

## New in Slice 46
- `json.dumps(payload).replace("<", "\\u003c")` makes a JSON-LD block safe inside a `<script>`:
  the text `\u003c` is the same character to a JSON reader, so a product name holding `</script>`
  cannot end the element early (`apps/storefront/seo.py`, `dump_json_ld`). .NET comparison:
  `JsonSerializer.Serialize` followed by a `Replace` of every `<`, `>` and `&` (`\u003c` etc.).- A generator expression inside `"".join(...)` builds the XML without a temporary list:
  `"".join(f"<url><loc>{...}</loc></url>" for path in sitemap_paths())`. Nothing is built until
  `join` asks for the next piece (`apps/storefront/seo.py`). .NET comparison: a `StringBuilder`
  loop, or `string.Concat(paths.Select(p => ...))`.- `any(key != "page" for key in request.GET)` answers "is this address filtered?" without copying
  the query dict; iterating a `QueryDict` yields one entry per **name**, so a blank `?min_price=`
  still counts as a filter (`apps/storefront/seo.py`, `canonical_url`). .NET comparison:
  `Request.Query.Keys.Any(k => k != "page")`.- A template **block with a default body** lets one page change a shared tag:
  `<html lang="{% block html_lang %}en-IN{% endblock html_lang %}">` renders `en-IN` unless a child
  template overrides it (`templates/base.html`). .NET comparison: a layout with a virtual property
  and a default implementation.- A lazy string is formatted with its own `%` **after** `str()` turns it into text:
  `str(HOME_TITLE) % {"shop": name}`, because a `gettext_lazy` proxy only resolves when it is read
  (`apps/storefront/presentation.py`). .NET comparison: calling `.ToString()` on a resource lookup
  before `string.Format`, instead of formatting the resource object itself.

## New in Slice 47
- A **closure over a flag** lets a helper report success without returning it: `send()` inside
  `notify_credit_reminder` sets `sent = True`, and `nonlocal sent` is what allows that inner
  function to write the outer variable. Without `nonlocal`, the assignment would create a new
  local name and the outer flag would never move (`apps/notifications/order_notices.py`).
  .NET comparison: a captured local in a lambda, which C# allows without any keyword.
- A **dict comprehension with `enumerate(..., start=1)`** numbers the DLT variables:
  `{f"VAR{number}": value for number, field in enumerate(fields, start=1)}` turns the tuple of
  field names into `{"VAR1": ..., "VAR2": ...}` with no index arithmetic
  (`apps/notifications/messages.py`, `notice_variables`). .NET comparison: `fields.Select((f, i) =>
  $"VAR{i + 1}")` zipped into a dictionary.
- A **`Mapping` check before `.get`** keeps a settings value safe: `SMS_VARIABLE_ORDER`-style lookups
  read `settings.MSG91_TEMPLATE_IDS` through `isinstance(templates, Mapping)` first, because
  `env.dict` returns a dict but an override in a test could set anything, and `.get` on the wrong
  type raises (`apps/notifications/msg91.py`, `_template_id`). .NET comparison:
  `value as IDictionary<string, string>` before indexing.
- A **local import inside a function** breaks an import cycle: `delivery._queue_retry` imports
  `retry_notification` at call time, because `tasks.py` imports `delivery.py` at the top; the
  import runs only when a retry is actually queued (`apps/notifications/delivery.py`).
  .NET comparison: resolving a service from the container at the call site instead of injecting it
  in the constructor.
- **`lambda: ...` as a zero-argument callable** is how the caller hands work to `deliver` without
  it knowing about SMS or email: `send=lambda: get_sms_backend().send_notice(...)` runs only
  inside `deliver`'s `try`, so one failure is logged and never raised
  (`apps/notifications/order_notices.py`). .NET comparison: passing `() => SendAsync()` as an
  `Action` or `Func<Task>`.

## New in Slice 48
- **`F("searches") + 1` is a database expression, not a number**: `SearchTermDay.objects.filter(pk=...).update(searches=F("searches") + 1)
  makes the database add one to the value it holds right now, so two searches at the same moment both count
  (`apps/storefront/search_log.py`). .NET comparison: `ExecuteUpdate(s => s.SetProperty(x => x.Searches, x => x.Searches + 1))`.
- **A queryset `update()` skips `auto_now`**, so a column that should move is named by hand:
  the same call passes `updated_at=timezone.now()` beside the `F()` expression, because `save()` is what normally
  refreshes that field (`apps/storefront/search_log.py`). .NET comparison: setting `UpdatedAt` yourself in a
  `ExecuteUpdate`, because no change tracker is watching.
- **`ipaddress.ip_address("1.2.3.4")` raises `ValueError` for anything that is not an address**, which is the
  cheapest way to refuse a header a visitor typed: try it, `pass` on the error, and fall back to the real
  connection address (`apps/core/ratelimit.py`). .NET comparison: `IPAddress.TryParse`.
- **`dict(zip(...))`-free pairing by sorting**: `sorted(lots, key=lambda lot: (lot.created_at, lot.pk), reverse=True)`
  orders the received lots newest first, and the tuple second key breaks a tie between two lots saved in the same
  microsecond (`apps/inventory/alerts.py`). .NET comparison: `OrderByDescending(x => x.CreatedAt).ThenByDescending(x => x.Id)`.
- **`@dataclass(frozen=True)` as a small read-only row**: `LowStockRow` and `ExpiryRow` carry only the values a line
  of an email prints, so a test can build one without a database and the reader cannot change it
  (`apps/inventory/alerts.py`). .NET comparison: a positional `record` with `init`-only properties.

## New in Slice 49
- **An expression index puts a function into the index itself**: `GinIndex(OpClass(Upper("name_en"),
  name="gin_trgm_ops"))` indexes `UPPER(name_en)` with the trigram operator class, which is the only
  thing that can answer Django's `icontains` on PostgreSQL, because it compiles to
  `UPPER(col) LIKE UPPER(%s)`. The operator class is what a **plain** column index cannot offer here.
  Django compiles `OpClass` correctly only when `"django.contrib.postgres"` is in `INSTALLED_APPS`
  (`apps/catalog/models.py`). .NET comparison: a computed or filtered index declared in the model
  configuration, where the expression must match the query exactly.
- **`CaptureQueriesContext(connection)` is a context manager that records the SQL a block runs**:
  `with CaptureQueriesContext(connection) as queries:` then `len(queries.captured_queries)` is the
  query count, which is how a budget of "the count plus two" is asserted
  (`apps/storefront/tests/test_query_budgets.py`). .NET comparison: an EF Core
  `DbCommandInterceptor` collecting commands, or MiniProfiler around one request.
- **`never_cache` and `cache_control` are two different decorators**: `@never_cache` is the safe
  default for a private page (it sends `no-store` and `private`);
  `@cache_control(public=True, max_age=3600)` is the deliberate exception for a file that is the
  same for everybody (`apps/storefront/views.py`). Both wrap the response on the way out, so the
  decorator order matters only for which response they see. .NET comparison: setting the
  `Cache-Control` header in middleware versus on one endpoint with `[ResponseCache]`.

## New in Slice 50
- **`json.dumps` is the safe way to put a value inside JavaScript**: `json.dumps(value)` returns
  the quotes as well as the text and escapes the quotes and backslashes inside it, so
  `pwa.js_literal("badshah-")` gives `"badshah-"` and the template prints it with `|safe`
  (`apps/storefront/pwa.py`, `templates/pwa/sw.js`). .NET comparison: `JsonSerializer.Serialize`
  or `JsonConvert.ToString`, which is what a Razor view would use instead of hand-quoting.
- **`"[" + ", ".join(items) + "]"` builds a JavaScript array from a Python list**: a generator
  expression inside `join` needs no brackets of its own, so `js_array(pwa.NEVER_INTERCEPT_PREFIXES)`
  renders `["/admin/", "/staff/", "/payments/"]` (`apps/storefront/pwa.py`). .NET comparison:
  `string.Join(", ", items)` wrapped in brackets.
- **`enumerate` gives the position and the value together**: `for position, character in
  enumerate(phone.strip()):` is why only the first character may become the `+` of a `tel:` address
  (`apps/storefront/pwa.py`). .NET comparison: a `for` loop with an index variable, or `Select((x, i) =>`.
- **`require_GET` turns every other method into a 405 by itself**: `@require_GET` on the three new
  views means a POST never reaches the body (`apps/storefront/pwa_views.py`). .NET comparison:
  `[HttpGet]` on an action, except that Django answers 405 rather than routing elsewhere.
- **`monkeypatch.setattr(module, "NAME", value)` changes a module's constant for one test**: the
  view reads `pwa.CACHE_VERSION` at request time, so the cache names follow the patched value and
  the worker's version rule is testable without editing the file (`test_pwa_service_worker.py`).
  .NET comparison: swapping a static readonly field through reflection in a unit test.

## New in Slice 51
- **`ord` turns a character into its code point, and `0x` writes a number in hex**: `is_devanagari` compares `ord(character)` with `DEVANAGARI_FIRST = 0x0900` and `DEVANAGARI_LAST = 0x097F`, which is the Devanagari block of Unicode (`apps/orders/invoice_pdf.py`). `"\u200d"` is one character written as an escape, not six. .NET comparison: `char.ConvertToUtf32` and `'\u200d'`.
- **A `for` loop over a string gives you its characters, one at a time**: `for character in text:` in `pdf_text` builds a new list instead of editing the string, because a Python string cannot be changed in place (`apps/orders/invoice_pdf.py`). .NET comparison: `foreach (var c in text)`.
- **`kept[-1]` is the last item of a list**: the joiner rule asks whether the previous kept character was Devanagari, so it reads `is_devanagari(kept[-1])` and never indexes a position (`apps/orders/invoice_pdf.py`). .NET comparison: `kept[kept.Count - 1]`, and the `kept and ...` test before it is the C# empty-check.
- **A tuple cannot be changed in place, so it is replaced**: `_split_runs` grows the last run with `runs[-1] = (runs[-1][0] + character, in_run)`; a list of two-item tuples reads better than a small class here (`apps/orders/invoice_pdf.py`). .NET comparison: replacing an element of a `List<(string, bool)>` with a new `ValueTuple`.
- **`Path(settings.BASE_DIR) / "static" / "fonts"` joins a path with the `/` operator**: `pathlib` overloads the operator on purpose, and `path.is_file()` is the readable test before opening it (`apps/orders/invoice_pdf.py`). .NET comparison: `Path.Combine`.
- **A subclass may call `super().process_request(request)` and then add its own rule**: `ShopLocaleMiddleware` runs Django's own language choice first and then activates `settings.LANGUAGE_CODE` again for `/admin/` and `/staff/`, so the staff area never follows the visitor (`apps/core/middleware.py`). .NET comparison: overriding a middleware's `InvokeAsync` and calling the base first.
- **`typing.cast("Any", value)` tells the type checker to trust you**: `request.POST` is read-only in `django-stubs`, so the view copies it, changes the copy and casts it back when it hands it to Django's `set_language` (`apps/storefront/views.py`). It changes no runtime behaviour at all. .NET comparison: a cast on an interface reference.
- **`translation.override("hi")` is a `with` block that changes the active language for its lines only**: the plumbing test switches to Hindi, calls `gettext` on a Django message and switches back automatically at the end of the block (`apps/storefront/tests/test_hindi_plumbing.py`). .NET comparison: an `IDisposable` scope that sets the current culture and restores it.
- **A module-level `None` holds a value made on first use**: `_cell_style()` builds the reportlab style once and keeps it in `_CELL_STYLE`, with `global` naming the variable it replaces (`apps/orders/invoice_pdf.py`). .NET comparison: a `Lazy<T>` or a static field with a null check.
- **(name_hi or "").strip() is the short way to ask "has text after the spaces?"**: `""` stands in for a blank name, `strip()` drops the spaces at both ends and an empty result is false, so a Hindi name of only spaces falls back to English (`apps/catalog/names.py`). .NET comparison: `(nameHi ?? string.Empty).Trim().Length > 0`.

## New in Slice 52
- **`secrets.token_urlsafe(16)` makes a value nobody can guess**: it reads 16 random bytes and writes them as 22 URL-safe characters, which is exactly what a Content-Security-Policy nonce needs, and its 128 bits cannot be predicted by a page that tries to reuse one (`apps/core/csp.py`). `secrets` is used instead of `random` because `random` is a maths function with a predictable pattern. .NET comparison: `RandomNumberGenerator.GetBytes` with `Convert.ToBase64String`.
- **A class with `__call__` is a function that remembers its arguments**: `ContentSecurityPolicyMiddleware` keeps the next middleware or view in `self.get_response` and `__call__(self, request)` runs it, which is Django's new-style middleware (`apps/core/csp.py`). Django builds the object once and calls it once per request. .NET comparison: a class holding a `Func<HttpRequest, HttpResponse>` field and implementing an `InvokeAsync` method.
- **`Callable[[HttpRequest], HttpResponse]` is the type of a function**: it says "anything I can call with one request and get a response from", which is what `get_response` is, so mypy checks how the middleware stores and calls it (`apps/core/csp.py`). .NET comparison: a delegate type such as `Func<HttpRequest, HttpResponse>`.
- **`setattr` and `getattr` reach an attribute the type checker does not know**: a Django request accepts any attribute at run time, but `django-stubs` only declares the ones Django ships, so the middleware writes the nonce with `setattr(request, "csp_nonce", nonce)` and reads it with `getattr(request, "csp_nonce", "")` (`apps/core/csp.py`). The default in `getattr` is why a hand-built test request works. .NET comparison: a `ConditionalWeakTable` or a dynamic property bag, with `GetValueOrDefault`.
- **`a & b` on two sets keeps only what is in both**: the sitemap asks for the categories that are visible AND hold a product, and writes `visible_category_ids & categories_with_products` instead of a loop with an `if` (`apps/storefront/seo.py`). `|` is the union and `-` the difference. .NET comparison: `HashSet<T>.IntersectWith`.
- **A `for` can unpack a pair in one step**: `.values_list("category_id", "slug")` gives a row of two values, so `{category_id for category_id, _slug in product_rows}` reads the first column and `for _category_id, slug in product_rows:` reads the second (`apps/storefront/seo.py`). A leading underscore says "I need the position, not the value". .NET comparison: `foreach (var (categoryId, slug) in rows)` with tuples.
- **`text.partition(" ")` splits at the FIRST match into three parts**: it returns `(before, separator, after)`, so `part.partition(" ")` reads a policy directive as its name and all of its sources, even when a source itself holds a space (`apps/core/tests/test_csp_middleware.py`). `split(" ", 1)` is the two-part version. .NET comparison: `string.Split(' ', 2)`.

## New in Slice 53
- **`f"https://{ACCOUNT_ID}.r2.cloudflarestorage.com"` puts a variable inside a string**: the braces are replaced by the value on the right of `=`, which is how the R2 endpoint and the media address are built without `+` (`badshahstore/settings/prod.py`). `{R2_MEDIA_HOST!r}` adds `!r` to print the value as Python sees it, quotes included, which is what a refusal message wants. .NET comparison: `$"https://{accountId}.r2.cloudflarestorage.com"`.
- **`[*old_list, new_item]` copies a list and appends in one expression**: the `*` unpacks every item of the old list into the new list literal, so the original is never changed (`badshahstore/settings/prod.py`). Append only when the item is not already there, and a host listed twice cannot happen. .NET comparison: `oldList.Append(newItem).ToList()`, and `.ToList()` is the part that copies.
- **A list comprehension with an `if` filters while it builds**: `[name for name, value in R2_REQUIRED.items() if not value]` walks the dict's pairs and keeps only the names whose value is blank, which is how one `ImproperlyConfigured` names every missing variable (`badshahstore/settings/prod.py`). `not value` is true for the empty string. .NET comparison: `dict.Where(pair => string.IsNullOrEmpty(pair.Value)).Select(pair => pair.Key)`.
- **`call_command("clearsessions")` runs a management command as a plain function**: a Celery task has no terminal to type `manage.py clearsessions` into, and `call_command` is the supported way to run the same command from Python, so the session clean-up job is Django's own code (`apps/core/tasks.py`). .NET comparison: calling the command's service class directly instead of through `Program.Main`.
- **`delete()` returns two things**: `.delete()` gives `(total_rows, {model_label: count})`, where the total counts the cascaded child rows too. The cart count is `details.get(Cart._meta.label, 0)` — the entry for that one model, with `0` for the empty case — which is why the task does not return the first number (`apps/cart/tasks.py`). `_deleted, details = ...` is tuple unpacking, and the leading underscore says the first value is not used. .NET comparison: `(int total, Dictionary<string, int> perTable) = context.SaveChanges...`.
- **`Model.objects.filter(pk=...).update(...)` skips `save()`**: the rows change with one SQL `UPDATE`, so an `auto_now` field is **not** refreshed and a test can write an old `updated_at` on purpose, and the task is tested for the 30-day boundary (`apps/cart/tests/test_stale_cart_cleanup.py`). .NET comparison: `ExecuteUpdate` against the tracked `SaveChanges`.
- **`dict(R2_ENV)` copies a dict before one key changes**: the parametrized test builds its own copy for every case, so changing one variable in one test can never leak into the next (`tests/test_settings_production_stack.py`). .NET comparison: `new Dictionary<string, string>(original)`.
- **`vars(module)` is the module's own `__dict__`**: `"SECURE_HSTS_INCLUDE_SUBDOMAINS" not in vars(settings)` proves that `prod.py` sets no such switch, so Django's own default applies, instead of asserting a value the module never wrote (`tests/test_settings_production_stack.py`). .NET comparison: `typeof(X).GetFields(BindingFlags.DeclaredOnly)`.
- **A fixture imported into a test module is a fixture of that module**: `from tests.test_settings import _clear_settings_modules` makes pytest register it here too, `autouse` flag included, which is how two test files share one isolation fixture without a `conftest.py`. The `# noqa: F401` is needed because the name looks unused — pytest, not the code, is what uses it (`tests/test_settings_production_stack.py`). .NET comparison: sharing a base test class's `[TestInitialize]`.

## New in Slice 53b
- **`re.split` with one bracket group keeps the separators**: `SERVICE_HEADER.split(text)` returns `[before, name, block, name, block, ...]`, because a group inside the pattern is kept in the result. That is what turns one YAML file into a dict of service blocks without a YAML library: the odd positions are the names and the even ones the bodies (`tests/test_production_stack_files.py`, `_services`). .NET comparison: `Regex.Split` with a capture group, joined in pairs.
- **`range(1, len(parts), 2)` walks every second item**: the third argument is the step, so `parts[index]` is a name and `parts[index + 1]` its block; a plain `for index in range(len(parts))` would need a guard (`tests/test_production_stack_files.py`). .NET comparison: `Enumerable.Range(1, n).Where(i => i % 2 == 1)`.
- **`Path.read_text(encoding="utf-8")` returns the whole file as one string**: reading a Dockerfile, an nginx config or a shell script as text is what lets a test compare them, and `read_bytes()` is the same file as bytes when the question is about line endings (`\r\n` means CRLF) (`tests/test_production_stack_files.py`). .NET comparison: `File.ReadAllText(path, Encoding.UTF8)` and `File.ReadAllBytes`.
- **`text.split(opener, 1)[1]` cuts a file into sections**: splitting with `1` as the maximum splits once, so everything after the first `server {` is one piece; the same trick finds a location block or the part of a Dockerfile after `FROM nginx:` (`tests/test_production_stack_files.py`, `_location`). .NET comparison: `string.Split(separator, 2)`.
- **`line.partition("=")` splits a KEY=VALUE line into three parts**: it returns `(name, "=", value)`, and an empty separator is the signal that the line was not a setting at all, so a comment or a stray line is refused instead of half-read (`tests/test_production_stack_files.py`). .NET comparison: `string.Split('=', 2)` plus a length check.
- **A comprehension with `if` builds a filtered list in one line**: `[line for line in script.splitlines() if line.strip() and not line.strip().startswith("#")]` leaves only the real command lines, which is how the test asks "does the script ever run this?" without being fooled by the comment that explains why it does not (`tests/test_production_stack_files.py`). .NET comparison: `lines.Where(l => l.Trim() != "" && !l.Trim().StartsWith("#"))`.
- **`total.count(substring)` counts the occurrences of a word**: comparing `text.count("logging: *logging")` with the number of services proves that every container got the log limit, without parsing YAML (`tests/test_production_stack_files.py`). .NET comparison: `Regex.Matches(text, pattern).Count`.
## New in Slice 54
- **`sys.stdin.buffer` is the raw byte stream behind the text one**: a dump is bytes, and reading it as text would decode (and so corrupt) it, so `upload_backup` reads `sys.stdin.buffer.read()` and `latest_backup` writes `sys.stdout.buffer` (`apps/core/management/commands/upload_backup.py`). .NET comparison: `Console.OpenStandardInput()` instead of `Console.In`.
- **`io.BytesIO(payload)` makes bytes behave like an open file**: `upload_fileobj` wants something it can read from, so the bytes in memory are wrapped in a file-like object that never touches the disk (`upload_backup.py`). .NET comparison: a `MemoryStream` over a byte array.
- **An "aware" datetime knows its zone, a "naive" one does not**: `datetime(..., tzinfo=UTC)` is aware, and `moment.utcoffset() is None` is the test for a naive one, which `backup_key` refuses because two servers would name the same moment differently (`apps/core/backups.py`). `moment.astimezone(UTC)` converts an aware datetime, and `parsed.replace(tzinfo=UTC)` attaches a zone to one that was parsed without it. .NET comparison: `DateTimeOffset` against a bare `DateTime` with `Kind.Unspecified`.
- **`strftime` writes a date out and `strptime` reads one back**: `%Y`, `%m`, `%d`, `%H` and `%M` are placeholders, the `T` and `Z` are literal, and `strptime` is forgiving about leading zeros — so `parse_backup_time` writes the parsed value out again and compares the text, which is what makes it the exact inverse (`apps/core/backups.py`). .NET comparison: `ToString("yyyy-MM-ddTHHmmZ")` and `DateTime.TryParseExact`.
- **`isocalendar()` gives the ISO year, week and weekday**: `iso.year` and `iso.week` group 29 December 2025 with week 1 of 2026, because an ISO week belongs to the year holding its Thursday; grouping by the plain calendar year would split that one week across two (`apps/core/backups.py`). .NET comparison: `ISOWeek.GetYear` and `ISOWeek.GetWeekOfYear`.
- **`getattr(object, "name", default)` reads an attribute that may not exist**: `R2_BUCKET_NAME` is set by `prod.py` only when the media bucket is configured, so it is read with a default of `""` instead of assuming every settings module defines it (`apps/core/backups.py`). .NET comparison: a null-conditional read with a fallback.
- **`keep |= other` adds every item of one set to another**: `keep |= _newest_per_group(...)` is one line per retention window, and `|` is the union while `&` is the overlap (`apps/core/backups.py`). .NET comparison: `HashSet<T>.UnionWith`.
- **`labels[:keep]` is the first `keep` items, and `sorted(..., reverse=True)` puts the newest first**: a slice never raises when it asks for more items than there are, which is why three backups with a window of seven is not a special case (`apps/core/backups.py`). .NET comparison: `Take(keep)` on an ordered sequence.
- **`range(0, len(items), 1000)` walks a list in batches**: the third argument is the step, so each turn of the loop hands `delete_objects` at most the 1000 keys it accepts in one call (`upload_backup.py`). .NET comparison: `Enumerable.Chunk(1000)`.
- **A management command is a class with a `handle` method**: `class Command(BaseCommand)` gives `help` as its one-line description, `add_arguments(parser)` for its options, and `handle(*args, **options)` for the work; raising `CommandError` prints the message and exits non-zero, and `self.stdout` / `self.stderr` are the two streams (`apps/core/management/commands/latest_backup.py`). .NET comparison: a command verb with an execute method and a non-zero return code.
- **`raise CommandError(...) from exc` keeps the original cause**: `from exc` records the `OSError` underneath, so a traceback still shows why the upload failed even though the person sees one sentence (`upload_backup.py`). .NET comparison: `throw new XException("...", innerException)`.
- **`sentry_sdk.capture_exception` is a no-op when the SDK was never started**: with no DSN the client is `None`, so the call and `flush()` return without doing or sending anything, which is why the commands need no `if` around them (`upload_backup.py`, `report_backup_failure.py`). .NET comparison: calling a logger whose provider was never configured.
- **`env.float("NAME", default=0.1)` reads a decimal number**: `SENTRY_TRACES_SAMPLE_RATE` is used as a float and not as the text `"0.1"`, and django-environ has one reader per type (`badshahstore/settings/prod.py`). .NET comparison: `double.Parse(Configuration["..."])` with a fallback.
- **`value or None` turns a falsy value into `None`**: `SENTRY_RELEASE or None` sends `None` for "no release" instead of an empty string, which is the shape the SDK expects (`prod.py`). .NET comparison: `string.IsNullOrEmpty(x) ? null : x`.
- **A test fixture imported into a test module is a fixture of that module**: `from tests.test_settings import _clear_settings_modules` makes pytest register the autouse cleanup here too, with the `# noqa: F401` because pytest and not the code is what uses the name (`tests/test_settings_sentry.py`). .NET comparison: sharing a base test class's `[TestInitialize]`.

## New in Slice 57
- **`get_resolver().url_patterns` is a list of two kinds of object**: a `URLPattern` is one route (it has `.name` and `.pattern`), and a `URLResolver` is an `include()` that holds its own `url_patterns`; `isinstance(pattern, URLResolver)` picks them apart, and `yield from _walk(...)` forwards the inner generator's items one by one, which is how one function flattens the whole tree (`tests/test_route_inventory.py`). .NET comparison: an `IEnumerable<UrlRule>` that yields its children with `yield return` inside a `foreach`.
- **`@pytest.mark.parametrize("key", KEYS)` runs one test function once per value**: pytest builds the ids from the values, so a failure names the route instead of the line number, and two stacked decorators make the cross product (route × GET/POST). .NET comparison: `[Theory]` with `[InlineData]`, plus `[MemberData]` when the list is computed at import time.
- **`@dataclass(frozen=True)` builds a record that cannot be changed after it is made**: each field has a default, keyword arguments make an entry one line, `field(default_factory=dict)` gives every entry its own dict (a plain `= {}` would be one dict shared by all), and a `@property` such as `changes_state` computes a value from the fields (`apps/core/route_access.py`). .NET comparison: a `sealed record` with init-only properties and a default constructor.
- **`get_object_or_404` is not the only way to hide an object**: `Address.objects.get(user=user, pk=pk)` behind a try/except, and `Order.objects.filter(user=user, checkout_group=group).first()`, give the same plain 404 for "not mine" and "does not exist" because the owner is part of the query, not a check after it (`apps/accounts/services.py`, `apps/orders/services.py`). .NET comparison: `FirstOrDefault(x => x.Id == id && x.UserId == userId)` — never load the row and compare afterwards.
- **`@wraps(view)` makes a decorator wrapper look like the view it wraps**: it copies `__name__`, `__doc__` and `__dict__`, which is why `csrf_exempt` set on a view is readable from the URL pattern's callback, and `@login_required` inside `staff_required` answers a guest before the capability check runs (`apps/orders/staff_views.py`, `tests/test_route_inventory.py`). .NET comparison: an action filter plus `CallerMemberName`, except the attribute copy is explicit.

## New in Slice 58
- **A rolling 24-hour count is one `filter` with `Q` and a `count()`**: `OtpChallenge.objects.filter(Q(phone=phone) & Q(created_at__gte=timezone.now() - timedelta(hours=24))).count()` asks the database "how many rows in the last day", so the answer survives a restart and is right across two workers; `timedelta` is the length of time, and `__gte` is "greater than or equal" (`apps/accounts/sms_budget.py`). .NET comparison: `context.Challenges.Count(c => c.Phone == phone && c.CreatedAt >= DateTime.UtcNow.AddHours(-24))`.
- **A `Field` subclass with one method is a whole rule**: Django's password validators are classes with `validate(self, password, user=None)`; the class gets the password, may raise `ValidationError` with a message, and `get_help_text` and `deconstruct` let it show up in the form and in migrations (`apps/accounts/password_rules.py`). .NET comparison: an `IValidatableObject` or a custom `ValidationAttribute`, except the class is configured by name in a settings list.
- **`get_session_auth_hash` is the whole sign-out-everywhere trick**: it is a salted HMAC over the password hash; adding `session_epoch` to the message makes one counter bump change the hash, and `AuthenticationMiddleware` signs out every session whose stored hash no longer matches, so no session table is walked (`apps/accounts/models.py`, `apps/accounts/account_security.py`). .NET comparison: a per-user `SecurityStamp` that the cookie carries, compared on every request.
- **`salted_hmac` and `constant_time_compare` are one line each and never `==`**: `salted_hmac(key_salt, value).hexdigest()` hides the value, and `constant_time_compare(a, b)` compares two digests in time that does not leak how much matched (`apps/accounts/otp.py`). .NET comparison: `HMACSHA256` plus `CryptographicOperations.FixedTimeEquals`.
- **Env-var-driven test seams are replaced by a module-level `_now`**: `apps/accounts/session_lifetime.py` reads the clock through `_now()`, so a test sets `session_lifetime._now = lambda: fixed` and every middleware call sees the same time, which is freezegun without the dependency (`apps/accounts/tests/test_session_lifetime.py`). .NET comparison: an injected `IClock`/`TimeProvider`; here the module attribute is the injection point.

## New in Slice 59
- **`setattr(user, "otp_device", device)` sets an attribute the class never declares**: django-otp's login signal checks `hasattr(user, "otp_device")` and copies it into the session, so the shop sets it on the form's user object before Django signs the person in; `setattr` takes the name as a string, which is also what keeps the type checker quiet (`apps/accounts/admin_site.py`). .NET comparison: a property added by a library at runtime, or an entry in a dictionary of extras.
- **`path.startswith(("/a/", "/b/"))` tests two prefixes in one call**: `str.startswith` accepts a tuple, so the staff area is one comparison instead of two (`apps/core/staff_paths.py`). .NET comparison: `prefixes.Any(p => path.StartsWith(p))`, except it is built in.
- **A `select_for_update()` row that is deleted is a one-time token**: the recovery-code check locks the token row, deletes it and returns inside one `transaction.atomic()`, so two requests at the same moment cannot both spend the code (`apps/accounts/staff_two_factor.py`). .NET comparison: `DELETE ... WHERE id = @id` and checking the affected row count, inside one transaction.
- **`cache.add(key, 0, timeout)` then `cache.incr(key)` is a counter that starts once**: `add` only writes when the key is missing, so the window starts at the first failure and later failures never extend it (`apps/accounts/staff_login.py`). .NET comparison: `AddOrUpdate` with a sliding window, or a Redis `SET NX` plus `INCR`.
- **A migration may run Python with historical models**: `apps.get_model("accounts", "User")` returns a model built from the migration state, so the 72-hour data step uses the columns as they are at that point in history, not the current model (`apps/accounts/migrations/0013_user_must_change_password_and_more.py`). .NET comparison: a data migration script written against the schema of that version.
- **An `autouse` fixture in a `conftest.py` applies to one folder**: `cache.clear()` before and after every test under `apps/accounts/tests/` keeps a counter that lives only in the cache from leaking into the next test, which is invisible in a single-file run (`apps/accounts/tests/conftest.py`). .NET comparison: a `TestInitialize` method shared by a test namespace.

## New in Slice 59b
- **`select_for_update()` inside `transaction.atomic()` is the double-click guard**: the second approver's transaction waits at that line until the first one commits, then sees a request that is no longer PENDING and is refused, so the refund runs once (`apps/core/approvals.py:approve_request`). .NET comparison: `SELECT ... FOR UPDATE` inside a `TransactionScope`, or `UPDLOCK`.
- **`@wraps(func)` on a decorator keeps the wrapped function's name and docstring**: `queue_when_refused` catches `ApprovalRequired`, stores the request, and re-raises, so the service looks untouched to every caller and to Django (`apps/core/approvals.py`). .NET comparison: a middleware or an interceptor that rethrows after its own work.
- **`*args, **kwargs` let the wrapper accept any signature**: `def wrapper(*args, **kwargs): return func(*args, **kwargs)` forwards every argument without naming one, which is why one decorator works on `adjust_stock`, `record_payment` and `ensure_refund` alike (`apps/core/approvals.py`). .NET comparison: `params object[]`, except keyword arguments are named.
- **A `JSONField` holds strings because JSON has no `Decimal`**: the approval's `parameters` stores `"2000.00"` and the executor reads it back with `Decimal(str(...))`, so the stored amount never becomes a float (`apps/core/approvals.py:_execute`). .NET comparison: `JsonElement` plus `decimal.Parse` with `CultureInfo.InvariantCulture`.
- **`Q(...) | Q(...)` is an OR in one query**: `active_owners()` filters `Q(is_superuser=True) | Q(role=ROLE_OWNER)` so a superuser counts as an owner even without the role, and `exclude(pk=...)` then answers "is this the last one" (`apps/accounts/owner_protection.py`). .NET comparison: two `Where` calls combined with `||` in one expression tree.
