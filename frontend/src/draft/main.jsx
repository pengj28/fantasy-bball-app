import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import DraftApp from './DraftApp'
import '../shared/styles.css'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <DraftApp />
  </StrictMode>,
)
