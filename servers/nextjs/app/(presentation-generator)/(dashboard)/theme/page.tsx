import { getServerAuthStatus } from '@/utils/serverAuth'
import ThemePanel from './components/ThemePanel'

export default async function ThemePage() {
  const status = await getServerAuthStatus()
  return <ThemePanel canUploadFonts={status.authenticated && status.role === 'admin'} />
}
