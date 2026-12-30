# Student chat outside this service

A chat Worker at the network edge can serve library-linked Bookbot chats. This
service stays the source of books, content and settings, and keeps the record of
every chat. The Worker's engine and tests live in the student site repository.

The `/v1/edge` endpoints exist only when `EDGE_CHAT_TOKEN` is set, and accept only
that token. It opens nothing else.

| Endpoint | Use |
| --- | --- |
| `GET /edge/content?library=<uuid>` | Bookbot flows, themes, shared content, and settings of the libraries named |
| `GET /edge/works` | A digest per 500 work ids |
| `GET /edge/works/{bucket}` | The recommendable works in one group |
| `GET /edge/libraries/{uuid}/holdings` | Works the library holds |
| `PUT /edge/chats/{id}` | A report of what happened in a chat |

The reads carry an ETag, so a poll that finds nothing new costs one query and no
transfer.

## Which chats stay here

`campaign: true` on a library means a campaign applies to it now. A campaign can
change the flow, theme and books, so chats for that library must start here. The
same goes for signed-in readers and for flows in `library_link_flow_ids`, such as
the [Reading Passport](reading-passport.md).

## Reports

A report holds the chat as it stands plus the history and events since the last
one. The sender repeats it until it gets a 2xx, so storing a report twice, or an
old one after a newer one, changes nothing: `revision` decides which state wins,
and history and events take their ids from the chat id and sequence number.

Reported sessions have `info.source = "edge"`. A report can't change a session
that ran here, and nobody holds the stored `session_token`, so a reported chat
can't be continued here.

## Holdings

`preferred` lists works whose recommended edition is held, which ranks a book
higher. `held` lists works with any edition held, which is what `library_only`
allows. `/recommend` makes the same distinction.
