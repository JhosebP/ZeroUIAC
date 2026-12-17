import { afterRenderEffect, Component, ElementRef, inject } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { IonApp } from '@ionic/angular';
import { ControlService } from './core/services/control.service';

@Component({
  selector: 'app-root',
  templateUrl: 'app.component.html',
  styleUrls: ['app.component.scss'],
  imports: [IonApp, RouterOutlet, RouterLink, RouterLinkActive],
})
export class AppComponent {
  readonly control = inject(ControlService);
  private host = inject<ElementRef<HTMLElement>>(ElementRef);

  constructor() {
    afterRenderEffect(() => {
      if (this.control.authorized() || this.control.busy()) return;
      const root = this.host.nativeElement;
      if (root.ownerDocument.activeElement === root.ownerDocument.body) {
        root.querySelector<HTMLElement>('.pairing button:not(:disabled)')?.focus();
      }
    });
  }
}
