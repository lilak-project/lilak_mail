import './strings.js'
import { createRoot } from 'react-dom/client'
import 'racklist/rack.css'
import './mail.css'
import App, { Solo } from './App.jsx'

const solo = new URLSearchParams(window.location.search).get('solo')
createRoot(document.getElementById('root')).render(solo ? <Solo id={solo} /> : <App />)
