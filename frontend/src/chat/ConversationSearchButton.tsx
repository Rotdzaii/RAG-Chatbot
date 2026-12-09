import { SearchIcon } from '../SearchIcon'

export function ConversationSearchButton({ onClick, showLabel = false }: { onClick: () => void; showLabel?: boolean }) {
  return <button className={showLabel ? 'history-search-button history-search-button--labeled' : 'history-search-button'} type="button" aria-label="Tìm cuộc trò chuyện" title="Tìm cuộc trò chuyện" aria-haspopup="dialog" onClick={onClick}>
    <SearchIcon />
    {showLabel && <span>Tìm cuộc trò chuyện</span>}
  </button>
}
