# Anki Addons Catalog: AI-powered search across all add-ons, for users and developers

**Website: https://www.anki-addons-catalog.com**

All add-ons from AnkiWeb with GitHub and Anki Forum data, updated every day. For Anki users and add-on developers.

This is the support topic of Anki Addons Catalog. Ask questions, report problems and suggest ideas here.

## Who it is for

**Anki users** who look for add-ons:

- Find add-ons for your task, also when you do not know their names.
- Check if an add-on works on your Anki version and if it is still maintained.
- Find a maintained fork or an alternative when an add-on stopped working.

**Add-on developers**:

- Before you make a new add-on, check if a similar add-on already exists.
- See the forks, copies and other versions of your add-on, and compare them.
- See the history of your add-on over time, and all add-ons of a GitHub user.
- See new add-ons, rising GitHub stars and statistics of all add-ons (Anki versions, programming languages and more).
- Connect the [Anki Addons MCP server](https://github.com/Aleks-Ya/anki-addons-mcp) to your AI coding assistant, so it can use the add-on data while you work.

## What it does

Type what you need in plain words, for example "image occlusion that is still maintained". The AI (currently Claude) searches the catalog, checks whether the add-ons are still maintained, and recommends the best ones.

Try these questions:

- [Maintained forks of Review Heatmap](https://www.anki-addons-catalog.com/search?q=Maintained%20forks%20of%20Review%20Heatmap)
- [Best addons for learning Japanese kanji](https://www.anki-addons-catalog.com/search?q=Best%20addons%20for%20learning%20Japanese%20kanji)
- [Is the AnkiConnect addon still maintained?](https://www.anki-addons-catalog.com/search?q=Is%20the%20AnkiConnect%20addon%20still%20maintained%3F)

All other pages work without AI:

- **Browse**: all add-ons with filters: your Anki version, number of votes, recent updates, GitHub repository, forks, paid add-ons, categories and programming languages.
- **Add-on page**: AnkiWeb and GitHub data, "Will it work on my Anki?", history over time, similar add-ons and "Find alternatives".
- **Top**, **Categories**, **What's new** (new and updated add-ons) and **Stats**.

## How it compares

| | AnkiWeb | Anki Addons Catalog | Search engines (Google and others) | AI chats (ChatGPT, Claude and others) | Your AI assistant + [Anki Addons MCP server](https://github.com/Aleks-Ya/anki-addons-mcp) |
|---|---|---|---|---|---|
| Ask in plain words | ❌ | ✅ | ⚠️ Keywords | ✅ | ✅ |
| All add-ons on AnkiWeb | ✅ | ✅ | ⚠️ Only some | ⚠️ Only some | ✅ |
| Current data | ✅ Live | ✅ Updated every day | ⚠️ Pages can be old | ⚠️ Can be old, better with web search | ✅ Updated every day |
| Checks your Anki version | ⚠️ Shows the versions, you compare | ✅ Filter and "Will it work on my Anki?" | ❌ | ⚠️ Can guess | ✅ |
| Still maintained? (GitHub activity, archived repositories) | ⚠️ Only the update date | ✅ | ⚠️ You check yourself | ⚠️ Can guess | ✅ |
| Finds forks and alternatives | ❌ | ✅ | ⚠️ You search yourself | ⚠️ Can guess | ✅ |
| Forum and Reddit discussions | ❌ | ⚠️ Links to Anki Forum topics | ✅ | ⚠️ With web search | ⚠️ Anki Forum data |
| Can invent add-ons that do not exist | No | Rarely: answers use the catalog data | No | Yes | Rarely: answers use the dataset |
| Cost and setup | Free | Free, AI questions have limits | Free | Free plans and paid plans | Your AI assistant must support MCP |

AnkiWeb is the official source: install add-ons from there and read the reviews there.

## Where the data comes from

The catalog has data on every add-on on AnkiWeb, with GitHub and Anki Forum data, AI summaries and AI tags. The data is updated on this schedule:

- **Every day**: new, changed and removed add-ons.
- **Every month, on the 1st day**: a full refresh of all data of all add-ons.

The data comes from the [Anki Addons dataset](https://huggingface.co/datasets/Ya-Alex/anki-addons) ([topic on this forum](https://forums.ankiweb.net/t/anki-addons-dataset-a-detailed-list-of-addons/63090)).

The site is not affiliated with AnkiWeb or the Anki project.

## Good to know

- Changes from the last day can be missing. For add-ons that did not change on AnkiWeb, the GitHub data (stars, issues, commits) and the description can be up to one month old.
- AI answers, AI summaries and AI tags can be wrong. Check the AnkiWeb page before you install an add-on.
- To install an add-on, use **Tools → Add-ons → Get Add-ons…** in Anki and enter the add-on code from its page.
- AI search has a limit of questions per hour for each visitor and a daily limit for the whole site. When a limit is reached, the keyword search and all other pages still work.
- Privacy: your question is sent to Anthropic's Claude API to make the answer. The question and the answer are stored for 90 days without your IP address. No account and no tracking cookies.

## Use the data in your own AI assistant

The [Anki Addons MCP server](https://github.com/Aleks-Ya/anki-addons-mcp) gives the catalog's AI read-only access to the data. You can connect it to your own AI assistant (any assistant that supports MCP, for example Claude) at `https://mcp.anki-addons-catalog.com/mcp`.

## Report a problem or suggest an idea

Reply in this topic or open a [GitHub issue](https://github.com/Aleks-Ya/anki-addons-catalog/issues). Please include:

- the link to the page,
- your question, if the problem is in an AI answer,
- what you expected and what you got.

## Links

- Website: https://www.anki-addons-catalog.com
- Source code: [anki-addons-catalog](https://github.com/Aleks-Ya/anki-addons-catalog)
- Data: [Anki Addons dataset](https://huggingface.co/datasets/Ya-Alex/anki-addons) ([source code](https://github.com/Aleks-Ya/anki-addons-dataset))
- Data access for AI: [Anki Addons MCP server](https://github.com/Aleks-Ya/anki-addons-mcp), endpoint `https://mcp.anki-addons-catalog.com/mcp`
