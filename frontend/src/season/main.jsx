import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import SeasonApp from './SeasonApp'
import '../shared/styles.css'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <SeasonApp />
  </StrictMode>,
)
