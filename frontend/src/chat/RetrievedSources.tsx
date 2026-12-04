import type { QuestionSource, WebAnswer } from '../api'
import { formatSourceLocator } from './sourceLocator'

export function RetrievedSources({ documents = [], websites = [] }: {
  documents?: QuestionSource[]
  websites?: WebAnswer['sources']
}) {
  if (!documents.length && !websites.length) return null
  return (
    <details className="retrieved-sources">
      <summary>Nguồn đã tìm thấy · chưa xác minh trích dẫn</summary>
      <ul>
        {documents.map(source => (
          <li key={source.chunk_id}>
            {source.title || source.filename}{source.page_start != null && ` · ${formatSourceLocator(source)}`}
          </li>
        ))}
        {websites.map(source => (
          <li key={source.url}>
            {/^https?:\/\//i.test(source.url)
              ? <a href={source.url} target="_blank" rel="noopener noreferrer">{source.title || source.url}</a>
              : source.title}
          </li>
        ))}
      </ul>
    </details>
  )
}
