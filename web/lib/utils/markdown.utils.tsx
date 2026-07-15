/**
 * web/lib/utils/markdown.utils.tsx
 * Simple markdown-to-JSX converter for chat narratives
 * 
 * Handles basic formatting used in our schema exploration responses:
 * - **bold text**
 * - Line breaks
 * - Bullet points (• or *)
 * - Emoji preservation
 */

import React from 'react';

/**
 * Convert markdown-formatted text to JSX with proper styling
 */
export function renderMarkdown(text: string): React.ReactNode {
  if (!text) return null;

  // Split by double newlines to create paragraphs
  const paragraphs = text.split(/\n\n+/);

  return paragraphs.map((paragraph, pIdx) => {
    // Split by single newlines within paragraph
    const lines = paragraph.split('\n');

    return (
      <div key={pIdx} style={{ marginBottom: pIdx < paragraphs.length - 1 ? '14px' : 0 }}>
        {lines.map((line, lIdx) => {
          // Check if this is a bullet point line
          const bulletMatch = line.match(/^([•\*]\s+|[-]\s+)(.*)/);
          
          if (bulletMatch) {
            const content = bulletMatch[2];
            return (
              <div 
                key={lIdx} 
                style={{ 
                  display: 'flex', 
                  gap: '8px', 
                  marginBottom: lIdx < lines.length - 1 ? '6px' : 0,
                  paddingLeft: '4px'
                }}
              >
                <span style={{ color: 'var(--accent-text)', flexShrink: 0 }}>•</span>
                <span>{parseInlineFormatting(content)}</span>
              </div>
            );
          }

          // Regular line
          return (
            <div key={lIdx} style={{ marginBottom: lIdx < lines.length - 1 ? '6px' : 0 }}>
              {parseInlineFormatting(line)}
            </div>
          );
        })}
      </div>
    );
  });
}

/**
 * Parse inline formatting like **bold**
 */
function parseInlineFormatting(text: string): React.ReactNode {
  const parts: React.ReactNode[] = [];
  let lastIndex = 0;
  
  // Match **text** for bold
  const boldRegex = /\*\*([^*]+)\*\*/g;
  let match;
  
  while ((match = boldRegex.exec(text)) !== null) {
    // Add text before the match
    if (match.index > lastIndex) {
      parts.push(text.substring(lastIndex, match.index));
    }
    
    // Add bold text
    parts.push(
      <strong key={match.index} style={{ fontWeight: 700, color: 'var(--text)' }}>
        {match[1]}
      </strong>
    );
    
    lastIndex = match.index + match[0].length;
  }
  
  // Add remaining text
  if (lastIndex < text.length) {
    parts.push(text.substring(lastIndex));
  }
  
  return parts.length > 0 ? parts : text;
}

/**
 * Simple text-only version (strips formatting, for summaries)
 */
export function stripMarkdown(text: string): string {
  return text
    .replace(/\*\*([^*]+)\*\*/g, '$1')  // Remove bold markers
    .replace(/^[•\*\-]\s+/gm, '')        // Remove bullet markers
    .trim();
}
