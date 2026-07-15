# Agent Memory: The Stack That Works

## The Stack That Works

- **Short-term memory**: Redis or simple caching for recent conversations — nothing complicated needed.
- **Long-term memory**: Vector databases (Pinecone, Weaviate) for finding similar past conversations, plus a regular database for user preferences and facts.
- **Episode memory**: Store specific interactions and what worked — "last time user asked about X, this solution worked," not just random facts.

## Smart Memory Patterns

- Build a search system instead of cramming everything into prompts. When a question comes in, search for relevant past conversations and add that context to the response.
- Don't save everything forever. Once a task is done, keep the solution, discard the trial-and-error.
- Turn long conversations into short summaries — e.g., "User prefers React, reasons: components + TypeScript" instead of the full quote.

## What Actually Helps

- Recent conversations matter more than old ones, but don't lose valuable old insights — weight both recency and importance.
- Summarize conversation chunks instead of keeping raw chat logs, so the agent gets key points without detail overload.
- Score memories by relevance to the current context — e.g., prioritize flight/hotel memories during a travel conversation over random small talk.

## Tools That Work Well

- **Mem0**: handles deduplication and fact updates automatically.
- **LangGraph**: good for organizing complex memory relationships.
- **Vector database + Redis**: the reliable combo most people use.

## Common Mistakes

- Don't keep entire conversation histories in prompts.
- Don't treat all memories as equally important.
- Don't forget to clean up old, irrelevant memories.

## Bottom Line

- The goal isn't perfect memory — it's making the agent feel like it knows the user. Remembering "hates chitchat, prefers examples" beats perfect but useless memory.
- Build agents that learn from experience, not just respond to questions.
