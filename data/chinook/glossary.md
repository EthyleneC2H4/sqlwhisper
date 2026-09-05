# Chinook business glossary

## Sales

| Term | SQL meaning |
|---|---|
| customer / 客户 | One row in `Customer`; use `CustomerId` as the stable identity. |
| invoice / 发票、订单 | One purchase in `Invoice`; `Total` is the invoice total. |
| sales / revenue / 销售额、营收 | `SUM(Invoice.Total)` for invoice-level analysis; `SUM(InvoiceLine.UnitPrice * InvoiceLine.Quantity)` when grouping by track, album, artist, media type, or genre. |
| units sold / 销量 | `SUM(InvoiceLine.Quantity)`. Do not use the number of invoice-line rows when quantities may exceed one. |
| lifetime spend / 累计消费 | `SUM(Invoice.Total)` grouped by `CustomerId`. |
| unsold track / 从未售出的曲目 | A `Track` for which no matching `InvoiceLine.TrackId` exists. |

## Catalog and people

| Term | SQL meaning |
|---|---|
| artist / 艺术家 | `Artist`; albums connect through `Album.ArtistId`. Tracks connect to artists through `Track.AlbumId -> Album.ArtistId`. |
| album / 专辑 | `Album`; its tracks match on `Track.AlbumId`. |
| genre / 流派 | `Genre`; tracks match on `Track.GenreId`. |
| playlist / 播放列表 | `Playlist`; membership is the composite-key bridge table `PlaylistTrack`. Playlist names are not unique, so retain `PlaylistId` when grouping. |
| support representative / 客服代表 | `Customer.SupportRepId -> Employee.EmployeeId`. |
| manager / 经理 | The self-reference `Employee.ReportsTo -> Employee.EmployeeId`; the top employee has a NULL `ReportsTo`. |

## Data conventions

- `InvoiceDate`, `BirthDate`, and `HireDate` are timestamps stored in SQLite-compatible text form. Use `strftime` for year or month grouping.
- Country values use English names such as `Brazil` and `USA`; genre and artist values preserve their source spelling, such as `Rock`, `Jazz`, `Iron Maiden`, and `Led Zeppelin`.
- `Customer.Company`, `Customer.State`, and several other descriptive fields are nullable. Test missing values with `IS NULL`.
- Money outputs in this dataset use `ROUND(expression, 2)` where derived arithmetic could expose extra decimals.
- Ordered answers add a stable ID after the business sort key to make ties deterministic.
