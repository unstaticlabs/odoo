"""Tell a caller's wrong field name apart from a server failure on /json/2.

The ORM raises a plain ``ValueError`` both when a request names a field that
does not exist, or filters or sorts on a field that cannot be searched, and
when our own code does.  The first is the caller's mistake and deserves a 422
that names the field; the second is a real failure and must stay a 500.

``field_error_message`` returns the 422 text only when all of these hold:

1. the error is exactly a ``ValueError``, not a subclass;
2. its text is one of the ORM messages below, which give the field and, most
   of the time, the model;
3. the request arguments, as the caller sent them, name that field on that
   model, where that use needs SQL for a field without SQL;
4. the registry confirms the claim: the field does not exist, or it exists
   and cannot be turned into SQL (and, in a domain, has no search method).

Otherwise it returns ``None`` and the caller re-raises the original error.
These functions read only the registry: no environment, no record, no SQL.
"""

import ast
import re

_LITERAL = r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""

# Field unknown on the model; the ORM gives the field and the model.
_UNKNOWN_FIELD_MESSAGES = tuple(
    re.compile(pattern, re.DOTALL)
    for pattern in (
        # order, groupby, write and create (odoo/orm/models.py, query.py)
        rf"Invalid field (?P<field>{_LITERAL}) on model (?P<model>{_LITERAL})",
        # aggregates (odoo/orm/models.py)
        rf"Invalid field (?P<field>{_LITERAL}) on model (?P<model>{_LITERAL}) for .*\.",
        # read (odoo/orm/models.py, _determine_fields_to_fetch)
        rf"Invalid field (?P<field>{_LITERAL}) on (?P<model>{_LITERAL})",
        # write and create (odoo/orm/models.py)
        rf"Invalid field (?P<field>{_LITERAL}) in (?P<model>{_LITERAL})",
    )
)
# Field unknown in a domain condition (odoo/orm/domains.py).  The model and
# field are not quoted; the condition after them starts with the field
# expression, quoted.
_UNKNOWN_DOMAIN_FIELD = re.compile(
    rf"Invalid field (?P<path>.+?) in condition \((?P<expr>{_LITERAL}), ",
    re.DOTALL,
)
# A field without SQL in a domain condition (odoo/orm/domains.py).  The
# message does not give the model: the request does.
_UNSEARCHABLE_DOMAIN_FIELD = re.compile(
    rf"Field has no SQL representation because it is not stored "
    rf"in condition \((?P<expr>{_LITERAL}), ",
    re.DOTALL,
)
# A field without SQL in an order, a grouping or an aggregate
# (odoo/orm/fields.py, fields_relational.py).  str(field) is 'model.name'.
_UNSTORED_FIELD = re.compile(
    r"Cannot convert (?P<model>[\w.]+)\.(?P<field>\w+) to SQL because it is not stored",
)

# Where a request names a field.  A field without SQL is the caller's
# mistake only where SQL is needed: in a domain, an order, a grouping or an
# aggregate.  A field read or written by name only needs to exist.
_DOMAIN = "domain"
_SQL = "sql"
_NAMED = "named"
_SQL_USES = frozenset({_DOMAIN, _SQL})
_ALL_USES = frozenset({_DOMAIN, _SQL, _NAMED})

_SUBDOMAIN_OPERATORS = frozenset({"any", "not any", "any!", "not any!"})
_FIELD_LIST_ARGUMENTS = ("fields", "fields_to_export")
_ORDER_ARGUMENTS = ("order", "orderby")
_GROUPING_ARGUMENTS = ("groupby", "aggregates")
_VALUES_ARGUMENTS = ("vals", "vals_list")


def field_error_message(registry, model_name, kwargs, error):
    """Return the 422 text for a caller's wrong field name, or ``None``.

    ``registry`` is the database registry, ``model_name`` the model the
    request called, ``kwargs`` the request arguments as the caller sent them,
    and ``error`` the exception the call raised.  Any doubt returns ``None``,
    so that the original error goes on unchanged.
    """
    if type(error) is not ValueError:
        return None
    try:
        return _classify(registry, model_name, kwargs, error)
    except Exception:  # noqa: BLE001 - a classifier failure keeps the original error
        return None


def _classify(registry, model_name, kwargs, error):
    if len(error.args) != 1 or not isinstance(error.args[0], str):
        return None
    text = error.args[0]
    references = None

    def named(model, field, uses):
        nonlocal references
        if references is None:
            references = request_field_references(registry, model_name, kwargs)
        return any((use, model, field) in references for use in uses)

    for pattern in _UNKNOWN_FIELD_MESSAGES:
        if match := pattern.fullmatch(text):
            field, model = _literal(match["field"]), _literal(match["model"])
            if _is_unknown(registry, model, field) and named(model, field, _ALL_USES):
                return _unknown_message(model, field)
            return None

    if match := _UNKNOWN_DOMAIN_FIELD.match(text):
        field = _expression_field(_literal(match["expr"]))
        path = match["path"]
        suffix = f".{field}"
        if not field or not path.endswith(suffix):
            return None
        model = path[: -len(suffix)]
        if _is_unknown(registry, model, field) and named(model, field, _ALL_USES):
            return _unknown_message(model, field)
        return None

    if match := _UNSEARCHABLE_DOMAIN_FIELD.match(text):
        field = _expression_field(_literal(match["expr"]))
        if references is None:
            references = request_field_references(registry, model_name, kwargs)
        candidates = sorted(
            model for use, model, name in references if use == _DOMAIN and name == field
        )
        for model in candidates:
            if _is_unsearchable(registry, model, field):
                return _unsearchable_message(model, field)
        return None

    if match := _UNSTORED_FIELD.fullmatch(text):
        model, field = match["model"], match["field"]
        if not _is_unstored(registry, model, field):
            return None
        if references is None:
            references = request_field_references(registry, model_name, kwargs)
        for use, named_model, name in sorted(references):
            if name != field or not _is_unstored(registry, named_model, name):
                continue
            # A field with a search method is valid in a domain: if server
            # code then fails to sort on it, that is a server failure.
            if use == _DOMAIN and not _is_unsearchable(registry, named_model, name):
                continue
            if use not in _SQL_USES:
                continue
            # The ORM names the model that owns the column, which differs
            # from the requested model for a field inherited via _inherits.
            if named_model == model or _inherits_from(registry, named_model, field, model):
                return _unstored_message(named_model, field)
        return None

    return None


def request_field_references(registry, model_name, kwargs):
    """Return the ``(use, model, field)`` triples the request arguments name.

    A dotted path names one field on each model it crosses.  Nested
    domains (``any``) and nested ``specification`` levels are followed to
    their comodel.  A name the registry does not know ends its path.
    """
    references = set()
    if not isinstance(kwargs, dict):
        return references
    for argument in _FIELD_LIST_ARGUMENTS:
        for spec in _strings(kwargs.get(argument)):
            name = spec.split(":", 1)[0]
            # read() looks the whole string up on the called model, so a
            # dotted name is reported as one unknown field of that model.
            references.add((_NAMED, model_name, name))
            _path(registry, model_name, name, _NAMED, references)
    _domain(registry, model_name, kwargs.get("domain"), references)
    for argument in _ORDER_ARGUMENTS:
        _order(registry, model_name, kwargs.get(argument), references)
    for argument in _GROUPING_ARGUMENTS:
        for spec in _strings(kwargs.get(argument)):
            _path(registry, model_name, spec.split(":", 1)[0], _SQL, references)
    _specification(registry, model_name, kwargs.get("specification"), references)
    for argument in _VALUES_ARGUMENTS:
        values = kwargs.get(argument)
        for vals in values if isinstance(values, list) else [values]:
            if isinstance(vals, dict):
                references.update(
                    (_NAMED, model_name, key) for key in vals if isinstance(key, str)
                )
    return references


def _strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _path(registry, model_name, path, use, references):
    """Record each field of a dotted path; return the last comodel, if any."""
    model = model_name
    for name in path.split("."):
        references.add((use, model, name))
        field = _field(registry, model, name)
        if field is None or not field.relational:
            return None
        model = field.comodel_name
    return model


def _domain(registry, model_name, domain, references):
    pending = [(model_name, domain)]
    while pending:
        model, items = pending.pop()
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if not (isinstance(item, (list, tuple)) and len(item) == 3 and isinstance(item[0], str)):
                continue
            path, operator, value = item
            comodel = _path(registry, model, path, _DOMAIN, references)
            if comodel and operator in _SUBDOMAIN_OPERATORS and isinstance(value, (list, tuple)):
                pending.append((comodel, value))


def _order(registry, model_name, order, references):
    if not isinstance(order, str):
        return
    for term in order.split(","):
        words = term.split()
        if words:
            _path(registry, model_name, words[0].split(":", 1)[0], _SQL, references)


def _specification(registry, model_name, specification, references):
    pending = [(model_name, specification)]
    while pending:
        model, spec = pending.pop()
        if not isinstance(spec, dict):
            continue
        for name, sub in spec.items():
            if not isinstance(name, str):
                continue
            references.add((_NAMED, model, name))
            field = _field(registry, model, name)
            if field is None or not field.relational or not isinstance(sub, dict):
                continue
            pending.append((field.comodel_name, sub.get("fields")))
            _order(registry, field.comodel_name, sub.get("order"), references)


def _field(registry, model_name, field_name):
    if model_name not in registry:
        return None
    return registry[model_name]._fields.get(field_name)


def _is_unknown(registry, model_name, field_name):
    return model_name in registry and field_name not in registry[model_name]._fields


def _is_unstored(registry, model_name, field_name):
    field = _field(registry, model_name, field_name)
    return field is not None and not field.store and not field.compute_sql


def _is_unsearchable(registry, model_name, field_name):
    field = _field(registry, model_name, field_name)
    return field is not None and not field.store and not field.compute_sql and not field.search


def _inherits_from(registry, model_name, field_name, owner_model):
    """Whether ``model_name.field_name`` is ``owner_model.field_name`` via _inherits."""
    field = _field(registry, model_name, field_name)
    while field is not None and field.inherited:
        field = field.inherited_field
        if field is not None and field.model_name == owner_model and field.name == field_name:
            return True
    return False


def _literal(text):
    value = ast.literal_eval(text)
    if not isinstance(value, str):
        raise TypeError(text)
    return value


def _expression_field(field_expr):
    # A condition names a field, or a field and a property: 'field.property'.
    return field_expr.split(".", 1)[0]


def _unknown_message(model, field):
    return f"Invalid field {field!r} on model {model!r}. Call fields_get on {model!r} to list its fields."


def _unsearchable_message(model, field):
    return (
        f"Field {field!r} on model {model!r} is not stored and has no search: "
        "it cannot be used in a domain. Call fields_get and use a field whose "
        "'searchable' is true."
    )


def _unstored_message(model, field):
    return (
        f"Field {field!r} on model {model!r} is not stored: it cannot be used "
        "in an order, a grouping or an aggregate. Call fields_get and use a "
        "field whose 'sortable' or 'groupable' is true."
    )
