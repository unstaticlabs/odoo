# Navigation contract

The browser address is part of the user's workspace. A useful Odoo page must
survive refresh and browser Back/Forward without silently changing the records
the user was reviewing.

## Durable URL state

Stored window actions expose the following user-selected state in the URL:

- active search filters as a domain;
- grouping and list ordering;
- list page within a bounded interactive window;
- for a graph or a pivot, the measures, columns and type of chart on screen;
- the native action, menu, record and view identifiers.

Changing any of those values adds a browser-history entry. Back and Forward
restore both the visible URL and the corresponding records. Starting a new
search returns a paginated list to its first page. Values are encoded once, so
ordinary text containing `%`, `+`, `&`, spaces, apostrophes or non-ASCII
characters remains usable after a refresh.

Only portable user choices belong in this state. Action domains, security
context, current selections, unsaved edits, scroll position and other
session-only UI state stay out of the URL. A domain reconstructed from a URL
uses Odoo's native **Shared** search facet; it preserves the result set without
claiming to recreate the exact original search-control labels.

The URL of a graph or a pivot gives what is on screen, whether it comes from a
favorite, from the buttons of the view or from the headers of the table. The
groups of the chart, or the rows of the table, are the grouping of the URL. The
other settings (measures, columns, type and order of the chart) are in
`viewContext`. Only what differs from the defaults of the action is written, so
a view that shows its defaults keeps a plain URL. When the person has a default
favorite, all the settings are written, because a plain URL opens that favorite.
They are written also when the default filters of the action are removed and the
URL would be plain, because a plain URL applies those filters again. A grouping
by a custom property, a date property with its interval included, survives a
refresh like any other grouping. When the property was deleted, or its
definitions cannot be read, the graph or the pivot opens with its default
groups or rows and shows *Shared filters couldn't be applied* once (*Warning:
Not all shared filters applied* when the URL also holds a valid domain or valid
settings); its URL then no longer names the property. A URL grouping whose date
interval does not exist (for example `:fortnight`), on a field or on a
property, opens the default view with the same message, and so does an interval
on a property that is not a date, or a property that the *Group By* menu does
not offer (an HTML text or a separator). A list reads these URLs the same
way, also on a freshly opened page. A URL grouping by a date property without
interval groups it by month, as the *Group By* menu does. A date field without
interval stays as written: a pivot keeps such rows, by month, and its URL does
not change. A pivot that the person leaves and comes back to (breadcrumb,
browser Back) keeps the rows they chose, also when they are grouped by a
property.

The settings of a URL apply to the first load only. What the person chooses
afterwards wins, also after a new search. A setting is ignored when the view
does not know it, or when its field does not exist or is not readable for this
person: the view opens with its default and shows the same message as for a
shared filter that cannot be applied. An action that sets its own measures or
columns, such as **Analyse analytique**, still applies them again at each new
search; the URL then shows them.

Route offsets are accepted only from 0 through 10,000. A larger or malformed
offset is discarded before the first list query and the URL is canonicalized
to the first page. This keeps shared links useful without allowing a crafted
URL to force an arbitrarily expensive database offset. Page navigation beyond
that window remains available in the current session but is not written into a
shareable URL.

## Projects navigation

The **Projects** app name already opens the project overview, so the redundant
first **Projects** section is removed. The signed-in user's favorite active
projects sit after the primary task links and before the less-frequent
**Reporting** and **Configuration** sections.
Selecting a favorite opens that project's tasks as Kanban cards, using the same
native action as clicking the project card on the Projects home. It does not
open the project settings form. The native project filter, open-task filter and
task-creation defaults are preserved. Favoriting or unfavoriting a
project refreshes the menu after the change is saved. Saving a project name,
archive status, sequence, template status, company or visibility change also
refreshes the menu, so an existing favorite cannot keep a stale label or remain
visible after it leaves the user's scope.
Archive, unarchive and template-conversion actions refresh the menu too. These
refreshes run in order, so a delayed response cannot overwrite a newer favorite
state. If a refresh fails, a warning explains how to reload the page; the next
refresh can still succeed without undoing the saved project change.

The menu includes at most 12 favorites, ordered by project sequence, name and
identifier. This keeps the tablet and mobile navigation payload bounded for
users with large portfolios. The Project overview remains the complete place
to browse and manage every favorite; this cap does not remove or change any
project preference.

Favorite entries are generated through the current user's ordinary
`project.project` search. Record rules, selected companies, archived records
and project-template filtering therefore apply before a name or destination is
sent to the browser. The implementation does not use `sudo` and does not add a
new access path.

The action-risk inventory classifies `ir.ui.menu.load_web_menus` as read-only.
Its native menu lookup and authorized favorite-project search read records and
construct the response; they do not save menu or project records and have no
external side effects. No reversal through `ir.ui.menu.write` is needed. The
generated policy records are refreshed against the full product registry; the
classification does not grant access to projects the user cannot otherwise read.

On narrow desktop and tablet screens, favorite and native sections move into
Odoo's **More** menu as space runs out; mobile uses the application menu. When
favorites change while the number of hidden items stays the same, the **More**
menu now compares the actual section identities and refreshes immediately. The
previous count-only check could leave a removed favorite visible until another
resize. No horizontal page scrolling is required.

## Task references and milestones

Saved task Kanban cards show their existing task identifier as a compact `#ID`
below the task name. The task name remains the main label; users can refer to a
card without opening it. This adds no numbering scheme or stored task data.

Opening a milestone's tasks uses the milestone name for the breadcrumb and
browser title. The native milestone action retains its active identifier so
refresh can rebuild its task domain and creation defaults. Switching list and
Kanban views keeps that identity. Project task boards still use their project
name; generic task views retain their native title. If a milestone or project
is no longer readable, the title lookup keeps the native fallback without
raising a separate navigation error or reading with elevated permissions.

## Ownership and upgrade notes

Favorite-project entries and refresh behavior belong to `usl_project`. The URL
history behavior is a focused Web client patch because the action controller,
search model, list pager and list sorter must share one state lifecycle. Remove
that core patch if upstream Odoo adopts equivalent durable search, sort and
pagination routes.

The `usl_project` module version is bumped for the asset update. The change adds
no stored fields or persistent business data, so it needs no data migration and
is safe to roll back to the prior asset behavior.
