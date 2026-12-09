var FunctionDop = null;


function Event_Init(Controller) {
    $('.pts-event-list span').click(function () {
        var root = $(this);
        $('#Remarks').val('');
        if (root.attr('remark') == 'true') {
            $('.dialog-remark').dialog({
                title: 'Комментарий', width: 500, dialogClass: 'dialog-work', autoOpen: false, modal: true, buttons: [
                    {
                        text: 'Отправить', click: function () {
                            $(this).dialog('close');
                            Event_Go(Controller, root);
                        }
                    },
                { text: 'Закрыть', click: function () { $(this).dialog('close'); } }
                ]
            });
            $('.dialog-remark').dialog('open');
        }
        else {
            Select(root.text(), function () {Event_Go(Controller, root);});
        }
    });
    
    $('.pts-event-tabs span').click(function () {
        if ($(this).hasClass('active')) return;
        $(this).parent().find('span').removeClass('active');
        $(this).addClass('active');
        $(this).parent().next().find('>div').hide();
        $(this).parent().next().find('>div[vl="'+$(this).attr('vl')+'"]').show();
    });

    $('.pts-event-tabs').each(function () { $(this).find('span').eq(0).trigger('click');});
    $('.pts-event .text>span').each(function () {
        var tt=$(this).attr('st');
        if (tt == 'yellow') $(this).addClass('mdi mdi-information').css('color', 'silver');
        if (tt == 'green') $(this).addClass('mdi mdi-check-circle').css('color', tt);
        if (tt == 'red') $(this).addClass('mdi mdi-close-circle').css('color', tt);
    });
}


function Event_Go(Controller, root) {
    var vl = { table: root.attr('table'), status: root.attr('status'), user: root.attr('user'), remark: $('#Remarks').val() };
    //console.log(vl);
    SendModel(Controller, vl, function (res) {
        res = res.obj;
        for (var i = 0; i < res.length; i++) $('.pts-event[b=' + i + ']').html(res[i]);
        $('.table-pts[b=' + vl.table + ']  .pp-edit').unbind().removeClass('pp-edit').addClass('pp-no-edit');
        if (vl.table=='0') $('#RateUchYear').unbind().css('border', '0px solid black')

        Event_Init(Controller);
    });

    if (FunctionDop != null) FunctionDop();
}