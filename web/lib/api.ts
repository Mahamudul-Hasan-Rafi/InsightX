/**
 * API layer — currently returns dummy data.
 * Replace each function body with a real fetch() call once the backend is ready.
 * The NEXT_PUBLIC_API_URL env var holds the base URL (e.g. https://api.insightx.bank).
 */

import type {
  HistoryGroup, Conversation, Suggestion, DashStat, FrequentQuery, TokenUsagePoint,
  DbType, ConnectedSource, TableInfo, TableColumn, Relationship,
  User, GlossaryItem, ApiKey, ApiEndpoint, ModelOption, AppNotification,
} from './types';
import * as data from './dummy-data';

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? '';

export async function getChatHistory(): Promise<HistoryGroup[]> {
  // TODO: return fetch(`${API_BASE}/v1/conversations`).then(r => r.json())
  void API_BASE;
  return data.HISTORY;
}

export async function getConversation(id: string): Promise<Conversation | null> {
  // TODO: return fetch(`${API_BASE}/v1/conversations/${id}`).then(r => r.json())
  return data.CONVERSATIONS[id] ?? null;
}

export async function getSuggestions(): Promise<Suggestion[]> {
  // TODO: return fetch(`${API_BASE}/v1/suggestions`).then(r => r.json())
  return data.SUGGESTIONS;
}

export async function getDashStats(): Promise<DashStat[]> {
  // TODO: return fetch(`${API_BASE}/v1/dashboard/stats`).then(r => r.json())
  return data.DASH_STATS;
}

export async function getFrequentQueries(): Promise<FrequentQuery[]> {
  // TODO: return fetch(`${API_BASE}/v1/dashboard/frequent-queries`).then(r => r.json())
  return data.FREQUENT_QUERIES;
}

export async function getTokenUsage(): Promise<TokenUsagePoint[]> {
  // TODO: return fetch(`${API_BASE}/v1/dashboard/token-usage`).then(r => r.json())
  return data.TOKEN_USAGE;
}

export async function getDbTypes(): Promise<DbType[]> {
  // TODO: return fetch(`${API_BASE}/v1/sources/types`).then(r => r.json())
  return data.DB_TYPES;
}

export async function getConnectedSources(): Promise<ConnectedSource[]> {
  // TODO: return fetch(`${API_BASE}/v1/sources`).then(r => r.json())
  return data.CONNECTED;
}

export async function getSourceTables(_sourceId: string): Promise<TableInfo[]> {
  // TODO: return fetch(`${API_BASE}/v1/sources/${sourceId}/tables`).then(r => r.json())
  return data.TABLES;
}

export async function getTableColumns(_sourceId: string, _tableName: string): Promise<TableColumn[]> {
  // TODO: return fetch(`${API_BASE}/v1/sources/${sourceId}/tables/${tableName}/columns`).then(r => r.json())
  return data.TABLE_COLUMNS;
}

export async function getTableRelationships(_sourceId: string, _tableName: string): Promise<Relationship[]> {
  // TODO: return fetch(`${API_BASE}/v1/sources/${sourceId}/tables/${tableName}/relationships`).then(r => r.json())
  return data.RELATIONSHIPS;
}

export async function getUsers(): Promise<User[]> {
  // TODO: return fetch(`${API_BASE}/v1/users`).then(r => r.json())
  return data.USERS;
}

export async function getGlossary(): Promise<GlossaryItem[]> {
  // TODO: return fetch(`${API_BASE}/v1/glossary`).then(r => r.json())
  return data.GLOSSARY;
}

export async function getApiKeys(): Promise<ApiKey[]> {
  // TODO: return fetch(`${API_BASE}/v1/developer/api-keys`, { headers: authHeaders() }).then(r => r.json())
  return data.API_KEYS;
}

export async function getApiEndpoints(): Promise<ApiEndpoint[]> {
  // TODO: return fetch(`${API_BASE}/v1/developer/endpoints`).then(r => r.json())
  return data.API_ENDPOINTS;
}

export async function getModels(): Promise<ModelOption[]> {
  // TODO: return fetch(`${API_BASE}/v1/settings/models`).then(r => r.json())
  return data.MODELS;
}

export async function getNotifications(): Promise<AppNotification[]> {
  // TODO: return fetch(`${API_BASE}/v1/notifications`).then(r => r.json())
  return data.NOTIFICATIONS;
}

export async function sendInsightQuery(
  _sourceId: string,
  _question: string,
  _conversationId?: string,
): Promise<Conversation> {
  // TODO: return fetch(`${API_BASE}/v1/insights`, {
  //   method: 'POST',
  //   headers: { 'Content-Type': 'application/json' },
  //   body: JSON.stringify({ source: _sourceId, question: _question, conversationId: _conversationId }),
  // }).then(r => r.json())
  return data.SAMPLE_CHAT;
}
