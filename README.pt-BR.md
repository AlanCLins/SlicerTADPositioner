# TAD Positioner

[English](README.md) | Português

Extensão do 3D Slicer para mover mini-implantes (mini-implants, TADs) e outros objetos 3D (STL, PLY, OBJ) sobre tomografias. Os objetos podem ser, por exemplo, um botão para mostrar ao cirurgião onde colar ou um guia.

Testada no 3D Slicer 5.12.3 (macOS).

![TAD Positioner no 3D Slicer](Screenshots/1.png)

## Módulos

- **TAD Positioner** (Orthodontics): move mini-implantes (TADs) e outros objetos 3D com controles na vista 3D (círculos para girar, setas para mover) e nos cortes (ponto para arrastar, círculo para girar, Shift + clique), mede distâncias e salva o planejamento sem a tomografia.

## Instalar

1. No Slicer, abra **Edit > Application Settings > Modules**.
2. Em **Additional module paths**, adicione a pasta `modulo3dslicerminimp/TADPositioner` (a que contém o arquivo `TADPositioner.py`).
3. Reinicie o Slicer.
4. O módulo aparece em **Orthodontics > TAD Positioner**.

Neste computador, o módulo é carregado pelo arquivo `~/.slicerrc.py`, que o Slicer executa ao abrir. Se a pasta `modulo3dslicerminimp` mudar de lugar, atualize o caminho nesse arquivo. Para desinstalar, apague o arquivo.

## Objetos

- **Adicionar STL...** aceita STL, PLY e OBJ, inclusive vários de uma vez. A janela abre na última pasta usada.
- O objeto entra **na posição gravada no arquivo**, para a maxila, a mandíbula e os guias não saírem do lugar. Objetos com mais de 30 mm entram **travados**, para não serem arrastados sem querer; desmarque **Travado** para movê-los. Se ficar longe, use **Trazer para o centro do corte**, que o leva ao meio do corte axial.
- A lista mostra **todos os objetos da cena**, inclusive os carregados pelo Add Data ou arrastados do Finder. O nome é o do arquivo.
- O objeto selecionado na lista é o que se move.
- **Travado:** objeto travado não mostra controles e não se move. Os que entram na cena sem passar pelo botão **Adicionar STL...** (Add Data, arrastados do Finder ou que já estavam lá) chegam travados; desmarque para mover.
- O módulo não muda a cor dos objetos. O selecionado tem o contorno mais grosso nos cortes.
- **Remover** pede confirmação e não apaga o arquivo original.
- **Olhos da lista:** cada objeto tem três olhos; clique para mostrar ou esconder:
  - **3D:** o objeto na vista 3D;
  - **Cortes:** o contorno dele nos cortes;
  - **Margem:** uma **margem de segurança de 0,75 mm**, desenhada nos cortes como uma faixa laranja transparente em volta do objeto. A distância é medida em 3D, então vale também perto da ponta e da cabeça.
- **Criar mini-implante...** gera um mini-implante de desenho próprio (formato estimado, não é produto comercial) a partir do comprimento da rosca (4–20 mm), da altura do transmucoso (0–6 mm) e do diâmetro (1,2–2,5 mm). Na lista aparece, por exemplo, como `Ø1,5 × C8 × T2` (diâmetro × comprimento da rosca × transmucoso) e entra onde os três cortes se cruzam; um desenho na janela mostra o que é cada medida. A geração leva de 15 segundos a 1 minuto, dependendo do computador. A cabeça tem sextavado e fenda retangular de cantos arredondados, onde cabe fio 0,019 × 0,025".
- **Mudar medidas...** troca as medidas de um mini-implante criado. Ele fica no mesmo lugar e na mesma inclinação: o ponto onde a rosca encontra o transmucoso não sai do lugar.
- **Tomografia no 3D** mostra a tomografia na vista 3D, com a mesma barra **Preset** e **Shift** do módulo Volume Rendering (o Shift deixa o osso mais ou menos visível), sem precisar trocar de módulo. Na primeira vez usa o preset CT-Bone.

## Mover

### Vista 3D

| Controle | O que faz |
| --- | --- |
| Círculos | Giram o objeto em cada um dos três planos |
| Setas | Movem o objeto ao longo do eixo |
| Shift + seta | Move só as linhas (o centro do giro) |
| Shift + círculo | Gira só as linhas, sem girar o objeto; o botão **↺** volta as linhas ao lugar |
| O próprio objeto | Arrastar move no plano da tela |

Um dos eixos (azul) segue o longo eixo do objeto.

### Cortes

| Controle | O que faz |
| --- | --- |
| Ponto central ou o próprio objeto | Arrastar move o objeto no plano do corte |
| Círculo azul | Arrastar gira o objeto no plano do corte |
| Shift + clique | Leva o objeto até o ponto clicado, sem mudar a angulação; o centro do giro cai no ponto |

### Em qualquer vista

- **Option** (Mac) ou **Alt** (Windows) deixa o movimento mais lento.
- Clicar e arrastar outro objeto destravado o seleciona e move de uma vez. No 3D, clicar num objeto travado que está na frente (como a maxila) continua girando a câmera.
- O botão **Ajustar** desligado impede qualquer movimento.

## Cortes, medidas e planejamento

- **Cores:** cada mini-implante novo (criado, adicionado ou duplicado) entra com uma cor própria: cinza, ciano, laranja, roxo, rosa e depois verde, azul, vermelho, azul-marinho e verde-água. Modelos grandes mantêm a cor deles. Clique no quadradinho de cor da lista para trocar, ou em **Outra cor...** para qualquer cor. A cor é a mesma no 3D e nos cortes, fica salva no planejamento e pode ser desfeita.
- **Desfazer e refazer:** botões **↶ ↷**, ou Cmd + Z / Shift + Cmd + Z no Mac e Ctrl + Z / Shift + Ctrl + Z no Windows. Vale para adicionar, criar, mover, girar, trazer para o centro do corte, mudar medidas, travar, duplicar e remover. Um arraste inteiro é um passo só. O histórico é apagado ao fechar a cena.
- **Cortes:** escolher se os cortes ficam parados (padrão), acompanham o objeto ou alinham ao longo eixo.
- **Medidas:** clique em dois pontos para medir uma distância.
- **Salvar planejamento:** grava os objetos, as posições, os nomes, as travas e as margens em uma pasta, sem a tomografia. A janela sugere uma subpasta da tomografia com data e hora (por exemplo `Planejamento 2026-11-21 14h30`); se não for possível, abre na última pasta usada.
- **Retomar:** abra a tomografia e arraste o arquivo `planejamento.mrml` da pasta para o Slicer.

## Testes

No Slicer, com o módulo aberto, expanda **Reload & Test** (requer o modo de desenvolvedor) e clique em **Reload and Test**.

## Aviso

Ferramenta de apoio ao planejamento. Não substitui a conferência do profissional e não é um dispositivo médico aprovado.

## Idioma

O painel segue o idioma do Slicer (Edit > Application Settings > Internationalization). Se a internacionalização estiver desligada, segue os idiomas preferidos do sistema: num computador em português, aparece em português.

Para atualizar a tradução depois de mudar textos do módulo, rode `python3 Utilities/update_translations.py`.

## Autoria e licença

Alan Camara Lins (Brasil) – Instagram [@alancamaralins](https://www.instagram.com/alancamaralins/). Licença MIT (arquivo `LICENSE.txt`).
