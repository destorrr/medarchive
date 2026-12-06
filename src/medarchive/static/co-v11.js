/* CO V11: one application modal per consequential operation, no native confirms. */
function coModal(title,message,onConfirm,restoreFocus){
 if(document.querySelector('.co-modal[open]'))return;
 const dialog=document.createElement('dialog');dialog.className='co-modal';
 dialog.setAttribute('aria-labelledby','co-modal-title');dialog.setAttribute('aria-describedby','co-modal-message');
 const heading=document.createElement('h2');heading.id='co-modal-title';heading.textContent=title;
 const body=document.createElement('p');body.id='co-modal-message';body.textContent=message;
 const actions=document.createElement('div');actions.className='co-actions';
 if(onConfirm){const cancel=document.createElement('button');cancel.type='button';cancel.className='btn btn-secondary';cancel.textContent='Отмена';cancel.onclick=()=>dialog.close();actions.append(cancel);}
 const accept=document.createElement('button');accept.type='button';accept.className='btn btn-primary';accept.textContent=onConfirm?'Подтвердить':'Закрыть';
 accept.onclick=()=>{dialog.close();if(onConfirm)onConfirm();};actions.append(accept);
 dialog.append(heading,body,actions);document.body.append(dialog);
 dialog.addEventListener('close',()=>{dialog.remove();if(restoreFocus&&restoreFocus.isConnected)restoreFocus.focus();},{once:true});
 dialog.showModal();
}
window.coNotify=(message,focus)=>coModal('Внимание',message,null,focus);
document.addEventListener('submit',event=>{
 const form=event.target;
 if(!(form instanceof HTMLFormElement)||!form.dataset.coConfirm||form.dataset.coConfirmed==='1'||event.defaultPrevented)return;
 event.preventDefault();
 const message=form.id==='co-external-form'?'Оформить внешнее хранение для '+form.querySelectorAll('[name="card_ids"]').length+' карт?':form.dataset.coConfirm;
 const submitter=event.submitter;
 coModal('Подтверждение',message,()=>{form.dataset.coConfirmed='1';try{form.requestSubmit(submitter||undefined);}finally{delete form.dataset.coConfirmed;}},submitter);
});
/* A changed status or composition is sufficient feedback after success. */
const messages=[...document.querySelectorAll('main .flash')];
const notices=[...new Set(messages.filter(el=>!el.classList.contains('flash-success')).map(el=>el.textContent.trim()).filter(Boolean))];
messages.forEach(el=>el.remove());
if(notices.length)window.coNotify(notices.join('\n'));
