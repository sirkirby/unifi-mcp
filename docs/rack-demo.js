// Self-paced examples use fictional data. No requests go to a console.
(() => {
  const sessions = {
    network: {
      intro: 'Check the access points, then see which cameras are recording.',
      ask: 'Are my Wi-Fi and cameras working?',
      reads: [
        ['network', 'Wi-Fi', 'unifi_list_devices', 'All four access points are online. Next, check whether the cameras are recording.'],
        ['protect', 'Cameras', 'protect_list_cameras', 'All four cameras are connected. Only three are recording. Garage is set to Never.'],
      ],
      answer: 'Wi-Fi is up. The garage camera is connected, but recording is off.',
      follow: 'Which cameras are recording?',
      detail: 'Front door, garden and driveway are recording. Garage is the only exception.',
    },
    protect: {
      intro: 'Compare the garage camera’s connection with its recording settings.',
      ask: 'Why is the garage camera missing footage?',
      reads: [
        ['protect', 'Cameras', 'protect_list_cameras', 'Garage is online. The other 3 cameras are recording.'],
        ['protect', 'Settings', 'protect_get_camera', 'Recording mode · Never. Currently recording · No.'],
      ],
      answer: 'Garage is online, but its recording mode is set to Never.',
      follow: 'What should I check?',
      detail: 'Review the garage camera’s recording mode in Protect. I haven’t changed it.',
    },
    access: {
      intro: 'Check the front door and the hours on the electrician’s visitor pass.',
      ask: 'Is noon within the electrician’s visit?',
      reads: [
        ['access', 'Doors', 'access_list_doors', 'The front entrance is online and locked.'],
        ['access', 'Pass', 'access_list_visitors', 'Electrician · Today, 11:45 am to 3 pm.'],
      ],
      answer: 'Yes. The front door is locked. These checks don’t verify door access.',
      follow: 'When does the pass expire?',
      detail: 'At 3 pm today. No door was unlocked and no pass was changed.',
      note: 'Visitor passes require an Access API token.',
    },
    drive: {
      intro: 'Compare the size of the backup with the free space in the media pool.',
      ask: 'Can I back up another 1 TB this weekend?',
      reads: [
        ['drive', 'Storage', 'drive_list_storage_pools', 'Media pool · 8 TB capacity · 91% used.'],
        ['drive', 'Usage', 'drive_get_storage_usage', '720 GB available · 7.28 TB used.'],
      ],
      answer: 'You’re 280 GB short. The media pool has 720 GB free.',
      follow: 'What’s using the space?',
      detail: 'Shared drives use 6 TB, personal drives 1 TB and system data 280 GB.',
    },
    innerspace: {
      intro: 'Find the upstairs plan, then look for access points on that floor.',
      ask: 'Where are the upstairs access points?',
      reads: [
        ['innerspace', 'Plans', 'innerspace_list_floor_plans', 'Two floor plans · Ground floor and Upstairs.'],
        ['innerspace', 'Positions', 'innerspace_list_access_points', 'Upstairs · Hallway AP and Office AP.'],
      ],
      answer: 'The upstairs plan has two access points, one in the hall and one in the office.',
      follow: 'Is there one in the guest room?',
      detail: 'None on the plan. Placement alone can’t tell us signal strength.',
    },
    sitemanager: {
      intro: 'Check each console, then check its internet connection.',
      ask: 'Are both offices online?',
      reads: [
        ['sitemanager', 'Hosts', 'sitemanager_list_hosts', 'Two consoles connected to Ubiquiti’s cloud.'],
        ['sitemanager', 'Sites', 'sitemanager_list_sites', 'North · WAN healthy. South · WAN healthy.'],
      ],
      answer: 'Both office consoles are connected and both internet links report healthy.',
      follow: 'Which office is busier?',
      detail: 'North has 43 connected clients. South has 17.',
      note: 'Site Manager uses a separate cloud API key and a local MCP client, outside Home.',
    },
  };
  // Each row is a set of sample items returned by one read. Selecting one
  // changes the detail in the assistant's reply without sending a request.
  const aps = ['Office','Hall','Patio','Studio'].map(name => [name, 'Online', name + ' access point is online.']);
  const cameras = [
    ['Garage', 'Off', 'Garage is connected. Recording mode is set to Never.'],
    ...['Front door', 'Garden', 'Driveway'].map(name => [name,'Recording',name + ' is connected and recording.']),
  ];
  const results = {
    network: [aps, cameras],
    protect: [cameras, [
      ['Connection', 'Online', 'The garage camera is connected to Protect.'],
      ['Mode', 'Never', 'Garage is configured to never record.'],
    ]],
    drive: [
      [['Media pool', '91% full', '7.28 TB of 8 TB is in use.']],
      [['Shared', '6 TB', 'Shared drives use 6 TB.'], ['Personal', '1 TB', 'Personal drives use 1 TB.'], ['System', '280 GB', 'System data uses 280 GB.']],
    ],
    access: [
      [['Front door', 'Locked', 'The front entrance is connected and locked.']],
      [['Starts', '11:45 am', 'The visitor pass starts 15 minutes before noon.'], ['Ends', '3 pm', 'The pass expires at 3 pm today.']],
    ],
    innerspace: [
      [['Ground', 'Floor 1', 'Ground floor is the first plan.'], ['Upstairs', 'Floor 2', 'Upstairs is the second plan. Check access point positions next.']],
      [['Hall', 'Upstairs', 'The Hall AP is on the upstairs plan.'], ['Office', 'Upstairs', 'The Office AP is on the upstairs plan.']],
    ],
    sitemanager: [
      [['North', 'Online', 'The North console is connected.'], ['South', 'Online', 'The South console is connected.']],
      [['North', '43 clients', 'North has 43 clients and a healthy WAN.'], ['South', '17 clients', 'South has 17 clients and a healthy WAN.']],
    ],
  };
  const hero = $('#demo'), panel = $('.session');
  const readout = document.createElement('div');
  readout.className = 'readout';
  readout.setAttribute('role', 'group');
  readout.setAttribute('aria-label', 'Inspect sample results');
  $('.diagram').append(readout);
  const nodes = $$('.node'), run = $('.run'), inspect = $('.inspect');
  const exchange = $('.exchange'), evidence = $('#evidence');
  let product = 'network', step = 0;
  const icon = id => $('[data-example="' + id + '"] svg').outerHTML;
  const steps = ['Ask', 'Check', 'Read', 'Answer'];
  const track = $('.track');
  const dialog = $('#tools-dialog');
  const actions = {
    network: ['Check Wi-Fi', 'Check cameras'],
    protect: ['Check cameras', 'Check recording mode'],
    access: ['Check the door', 'Check the pass'],
    drive: ['Check storage', 'See usage'],
    innerspace: ['Find floor plans', 'Locate access points'],
    sitemanager: ['Check hosts', 'Check sites'],
  };
  steps.forEach((label, index) => {
    const button = document.createElement('button');
    button.onclick = () => jump(index);
    track.append(button);
  });

  function jump(i) {
    step = i;
    paint();
  }
  run.onclick = () => jump(step === 4 ? 0 : step + 1);
  inspect.onclick = () => dialog.showModal();
  dialog.addEventListener('click', e => {
    if (e.target === dialog) dialog.close();
  });

  function showResults(phase) {
    readout.hidden = !phase;
    readout.replaceChildren();
    if (!phase) return;
    const index = phase === 1 ? 0 : 1;
    const source = sessions[product].reads[index][0];
    const items = results[product][index];
    readout.dataset.kind = source;
    for (const [name, value, message] of items) {
      const tile = document.createElement('button');
      const warn = ['Off','Never','91% full'].includes(value);
      tile.classList.toggle('warn', warn);
      tile.innerHTML = icon(source) + '<span>' + name + '</span><b>' + value + '</b>';
      tile.setAttribute('aria-pressed', 'false');
      tile.onclick = () => {
        for (const other of readout.children) other.setAttribute('aria-pressed', other === tile);
        exchange.innerHTML = '<strong>' + names[source] + '</strong><span>' + message + '</span>';
      };
      readout.append(tile);
    }
  }

  function paint() {
    const { intro, ask, reads, answer, follow, detail } = sessions[product];
    const phase = Math.min(step, 3);
    hero.dataset.step = phase;

    showResults(phase);
    hero.dataset.scene = product;
    const active = reads[phase === 1 ? 0 : 1][0];
    hero.style.setProperty('--signal', phase ? 'var(--' + active + ')' : 'var(--accent)');
    for (const [i, b] of [...track.children].entries()) {
      b.textContent = i === 1 || i === 2 ? reads[i-1][1] : steps[i];
      b.setAttribute('aria-pressed', i === phase);
      b.classList.toggle('done', i < phase);
    }
    const lines = [intro, reads[0][3], reads[1][3], answer, detail];
    const labels = ['Demo', names[reads[0][0]], names[reads[1][0]], 'Assistant', 'Assistant'];
    $('.question').textContent = '“' + (step === 4 ? follow : ask) + '”';

    exchange.innerHTML = '<strong>' + labels[step] + '</strong><span>' + lines[step] + '</span>';
    run.textContent = [...actions[product], 'See the answer', follow, '↻ Start over'][step];
    run.setAttribute('aria-label', step === 3 ? 'Ask a follow-up: ' + follow : run.textContent);
    nodes.forEach((node,i) => {
      node.classList.toggle('active', phase === i+1 || phase === 3 && i === 1);
      node.setAttribute('aria-pressed', phase === i+1);
    });
  }

  function choose(id) {
    product = id;
    const { reads, note } = sessions[id];
    $('.session-head span').textContent = id === 'sitemanager' ? 'Cloud API · Local agent' :
      id === 'access' ? 'Bot · Access API key' : 'Bot session';
    $('.diagram img').hidden = id === 'sitemanager';
    $$('#examples a').forEach(a => a.setAttribute('aria-current', a.dataset.example === id));
    evidence.replaceChildren();
    const method = id === 'sitemanager' ? 'sitemanager_read' : 'unifi_read';
    const heading = document.createElement('small');
    heading.textContent = (id === 'sitemanager' ? 'Site Manager' : 'Relay · One console') + ' / ' + method;
    evidence.append(heading);
    reads.forEach(([productId,label,tool,result],i) => {
      const node = nodes[i];
      const title = id === 'network' ? names[productId] : label;
      node.hidden = false;
      node.innerHTML = icon(productId) + title;
      node.onclick = () => jump(i+1);
      hero.style.setProperty(i ? '--second' : '--first', 'var(--' + productId + ')');
      const row = document.createElement('a');
      row.href = '#tools';
      row.innerHTML = '<code>' + tool + ' ↗</code><span>' + result + '</span>';
      const args = document.createElement('pre');
      const input = tool === 'protect_get_camera' ? {camera_id: '<ID from protect_list_cameras>'} : {};
      args.textContent = JSON.stringify({tool, arguments: input}, null, 2);
      row.append(args);
      row.onclick = () => {
        dialog.close();
        apply(productId, tool, true);
      };
      evidence.append(row);
    });
    if (note) evidence.insertAdjacentHTML('beforeend', '<small>' + note + '</small>');
    jump(0);
  }

  $$('#examples a').forEach(a => {
    a.href = '#demo';
    a.onclick = e => {
      e.preventDefault();
      choose(a.dataset.example);
    };
  });

  panel.hidden = false;
  choose(product);
})();
