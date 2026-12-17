import { Routes } from '@angular/router';

export const routes: Routes = [
  { path: '', redirectTo: 'home', pathMatch: 'full' },
  { path: 'home', loadComponent: () => import('./home/home.page').then(m => m.HomePage) },
  { path: 'profiles', loadComponent: () => import('./profiles/profiles.page').then(m => m.ProfilesPage) },
  { path: 'history', loadComponent: () => import('./history/history.page').then(m => m.HistoryPage) },
  { path: 'help', loadComponent: () => import('./help/help.page').then(m => m.HelpPage) },
  { path: '**', redirectTo: 'home' }
];
